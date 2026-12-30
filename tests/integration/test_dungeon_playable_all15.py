"""TW 63.1.1.79 party play against a listening server and a temporary SQLite file.

Each newly created character receives a validated pre-entry loadout. The only
accelerator is a game clock: movement, cooldowns, monster attacks, status
effects, channel times and expiry advance together. Actions and observations
cross the same loopback gateway as an untrusted peer. No private encounter
data is used to choose the next step. See docs/dungeon_system_deep_audit.md.
"""
import asyncio
from collections import Counter
from contextlib import closing
from dataclasses import replace
import json
import math
import os
from pathlib import Path
import sqlite3
import time
from unittest.mock import patch

from hjyy.entities import player_avatar
from hjyy.gateway import session as gateway_session
from hjyy.entities.avatar_members import imp_bot_leader, imp_combat
from hjyy.protocol.entity_id import IdCodec
from hjyy.services import (actions, battle_hits, combat, dungeon, dungeon_cues, dungeon_flow, dungeon_interactions,
                           dungeon_mechanics, equip_repair, equipment,
                           level_cap, mail, p10_scene_actions, qinggong, recovery,
                           runtime, story_navigation, visibility, visits, world_traps,
                           xianyu_roof)
from hjyy.services.task_items import NORMAL_BAG
from hjyy.services.item_routing import destination
from hjyy.services.tw_contracts import sync_event
from hjyy.sync.store import _unpack
from hjyy.sync.p10_inventory import BANK, SOURCES
from scripts.dungeon_topology import inspect
from tests.e2e.support import OfflineTest
from tests.integration.dungeon_wire import GameTime, Phone, text
from tests.integration.dungeon_character import (
    BASIC, CLEANSE, HEAL, HUASHAN, MANA, POTION, RENEW, SCHOOL, WUDANG, clear_box, food_for, prepare_character)
from tests.integration.dungeon_party import PartyBattle, Voter
from tests.simulator.client import CHARACTER


SCENES = (2040, 2041, 2042, 2050, 2060, 2070, 2081, 2082, 2084, 2085, 2090, 2091, 2092, 2126, 2127)


class ProtocolAudit:
    """Read all journal records before rotation, retaining only aggregate counts.

    A long raid exceeds the journal's 4 MiB limit many times. Always let
    the real handler write the record and leave its retention policy intact.
    These counters are only read at the end, never used to drive the phone.
    """
    def __init__(self):
        self.events = Counter()
        self.relocations = Counter()
        self.rejections = Counter()

    def filter(self, record):
        row = json.loads(record.getMessage())
        event = row.get('event', '')
        self.events[event] += 1
        if (event.endswith(('_rejected', '_denied')) or event.startswith('reject')
                or event in ('position_correction', 'jump_recovery', 'avatar_died', 'boss_hit_failed')):
            self.rejections[event, row.get('reason')] += 1
        if event == 'local_relocation':
            self.relocations[row['source']] += 1
        return True


class DungeonPlayer(OfflineTest):
    report_environment = 'HJYY_DUNGEON_REPORT'

    async def asyncSetUp(self):
        asyncio.get_running_loop().set_debug(False)
        self.config = replace(self.config, framework=True, catalog_items=True, spaceno=74,
                              travel_checks=True, share_avatars=True, tick_seconds=.04,
                              id_format='base64', level_cap=None)
        await self.start()
        self.audit = ProtocolAudit()
        protocol = self.server.logs.handlers['protocol']
        protocol.addFilter(self.audit)
        self.addCleanup(protocol.removeFilter, self.audit)
        self.world = self.server.world
        self.tw = self.world.tw
        client = await self.client().__aenter__()
        await client.login(self.config.users[0])
        school = self.tw.get('school_show', SCHOOL)
        body = school['bodytype'][0]
        self.model_id = school['model_id_2'][0]
        self.model = self.tw.get('model', school['model_id_2'][0])
        with patch.dict(CHARACTER, school=SCHOOL, body_type=body):
            pid = await client.create('听雨少侠')
        await client.enter(pid)
        self.peer = Phone(client)
        self.addAsyncCleanup(self.peer.close)
        self.viewer = self.world.players[client.entity.guid]
        await self.world.change(client.entity.guid, 'dungeon_role', lambda state: prepare_character(state, self.world))
        await self.peer.wait_for(lambda: self.peer.props['base']['level'] == level_cap.HARD_CAP,
                                 desc='level and equipment')
        self.clock = GameTime()
        self.peer.now = lambda: self.clock.elapsed
        for manager in (self.world.dungeons, self.world.p11_team):
            self.enterContext(patch.object(manager, 'clock', self.clock.time))
        self.enterContext(patch.object(self.world.dungeons, 'monotonic', self.clock.monotonic))
        for module in (gateway_session, actions, player_avatar, imp_bot_leader, imp_combat, battle_hits, combat, dungeon, dungeon_cues, dungeon_flow,
                       dungeon_interactions, dungeon_mechanics, p10_scene_actions, qinggong, recovery, runtime,
                       story_navigation, visibility, visits, world_traps, xianyu_roof):
            if getattr(module, 'time', None) is time:
                self.enterContext(patch.object(module, 'time', self.clock))
        # Registry._read loads a private copy for hot reload. Its clock must
        # agree with the character tick or every delayed hit expires early.
        handler = self.server.avatar_members.current.by_name['combat_hit'].handler
        self.enterContext(patch.dict(handler.__globals__, time=self.clock))
        self.run_speed = self.tw.get('move_speed', 1)['run']
        DungeonPlayer.reset_controls(self)
        self.danger = {}
        for field in self.tw.rows['magic_fields'].values():
            if (field.get('use_skill_num') and field.get('movement') == 1 and field.get('center') in (2, 5)
                    and 0 < field.get('radius', 0) < 15 and field.get('use_skill_num_per')):
                self.danger.setdefault(field['use_skill_num'], []).append(field)
        self.trace = bool(os.environ.get('HJYY_DUNGEON_TRACE'))
        self.debug_battle = bool(os.environ.get('HJYY_DUNGEON_BATTLE'))

    def reset_controls(self):
        """Each connection owns its own inputs, cooldowns and observed hazards."""
        self.party = (self,)
        self.food = food_for(self.peer.props['base']['school'])
        self.cd = {}
        self.tid = 0
        self.skills_used = Counter()
        self.buttons = []
        self.flights = []
        self.chests = []
        self.portals = []
        self.crossings = []
        self.opens = []
        self.stamped = None
        self.reacted = 0
        self.dodges = 0
        self.avoided = set()
        self.markers = []
        self.edge_threats = set()

    def note(self, *description):
        if self.trace:
            print(self.scene, round(self.clock.elapsed, 2), self.peer.stages[-1:], *description, flush=True)

    def rows(self, key):
        return self.tw.rows.get(f'spaces.s{self.peer.raw.map_no}.{key}', {})

    async def step(self, seconds=0):
        """Run the ordinary game timers, including combat, at the packet boundary."""
        # During a long cast the server still processes enemies. Never step
        # over several attacks or defer an incoming stun until our cast ends.
        while (seconds > .4 and any(r.peer.props.get('combat', {}).get('in_battle') for r in self.party)
               and not self.peer.receipts['rpc_instance_get_email_reward']):
            await self.step(.2)
            seconds -= .2
        self.clock.elapsed += seconds
        hp = self.peer.props['attr']['HP']
        cursor = len(self.peer.hostile_casts)
        for role in self.party:
            player = role.viewer
            if not player.pending:
                async with player.lock:
                    await player.air.tick(player, self.clock.monotonic())
                    await player.combat.tick(player)
                    await recovery.tick(self.world, player)
                    if len(self.party) == 1:
                        await self.world.flush_owner(player)
        await self.world.dungeons.tick()
        for role in self.party:
            # A later party member's field can kill an earlier member's
            # target. Publish after all three ticks, before the next cue.
            if len(self.party) > 1:
                async with role.viewer.lock:
                    if not role.viewer.pending:
                        await self.world.flush_owner(role.viewer)
            await role.peer.barrier()
            await role.observe()
        if self.debug_battle and self.peer.battles:
            for when, source, args in self.peer.hostile_casts[cursor:]:
                self.note('incoming', args[1], 'at', round(when, 3), 'selected', source == self.stamped,
                          'range', round(math.dist(args[6], self.peer.raw.xyz), 3))
            if hp > self.peer.props['attr']['HP']:
                self.note('hurt', hp - self.peer.props['attr']['HP'], 'hp', self.peer.props['attr']['HP'],
                          'dodges', self.dodges)
        self.assertEqual(self.server.counters['rejected_moves'], 0, (self.where(), self.audit.rejections))
        self.assertEqual(self.server.counters['position_corrections'], 0, self.where())

    async def observe(self):
        # A follower may be targeted by 310 before the party reports the
        # failed no-death check. Never clear the receipt or journal entry.
        if (self.peer.deaths or not self.peer.props['attr']['HP']) and not getattr(self, 'healer', None):
            self.fail(f'avatar died {self.where()}')
        while self.peer.movies:
            no, token = self.peer.movies.pop(0)
            await self.peer.keyword('rpc_start_cutscene', cutscene_no=no, cutscene_id=token,
                                    skill_id_interrupted=0)
            await self.peer.keyword('rpc_stop_cutscene', cutscene_no=no, cutscene_id=token,
                                    skip=1, save=1)

    def where(self):
        p = self.peer
        return (self.scene, p.raw.map_no, p.stages[-4:], p.events[-5:], p.order,
                tuple(round(x, 2) for x in p.raw.xyz), p.props['attr']['HP'], self.tid)

    async def arrive(self, scene):
        p = self.peer
        await p.wait_for(lambda: p.raw.map_no == scene, desc=f'enter {scene}')
        await p.pose(p.raw.xyz, p.raw.yaw, moving=False)
        await p.barrier()
        await self.step(.1)

    async def enter(self, scene):
        self.scene = scene
        p = self.peer
        self.start_map = p.raw.map_no
        guide = self.tw.get('instance_guide', scene)
        await p.call('team_create', guide['member_limit'])
        await p.barrier()
        # TeamHandler.create:74, TeamInviteHandler:45,76–78. The
        # applicant consents on apply, both invitees answer the same vote.
        ids = [role.peer.raw.entity.id for role in self.party]
        for member in self.party[1:]:
            await p.call('team_invite', member.peer.raw.entity.id, self.config.server_id)
            await p.barrier()
            await member.peer.call('team_deal_invite', ids[0], '0', {})
            await member.peer.barrier()
        if len(ids) > 1:
            for role in self.party:
                await role.peer.wait_for(lambda: [i for i in role.peer.props['team']['members'] if i] == ids,
                                         desc='three-member team')
        await p.call('apply_enter_space', scene, b'', {})
        vote = None
        for member in self.party[1:]:
            token, = await member.peer.wait_rpc('rpc_start_fuben_vote')
            if vote is not None:
                self.assertEqual(token, vote)
            vote = token
            await member.peer.call('rpc_fuben_vote_result', token, 'a')
        for role in self.party:
            await role.arrive(scene)
            if vote is not None:
                self.assertEqual(role.peer.receipts['rpc_start_fuben_vote'], 1)
            self.assertEqual(role.peer.raw.space_id, p.raw.space_id)
            self.assertIn(scene, role.peer.space['fuben_info'])
            self.assertEqual(role.peer.props['attr']['HP'], role.peer.props['attr']['HP_MAX'])
        self.assertIn(scene, p.space['fuben_info'])
        self.assertIn(p.space['quest_no'], self.rows('quest'))
        self.assertIn('monster_target', p.space)
        self.assertIn('trap_target', p.space)
        self.space_id = p.raw.space_id
        self.initial = Counter(e.kind for e in p.entries.values())
        self.assertEqual(p.props['base']['level'], level_cap.HARD_CAP)
        self.assertEqual(p.props['attr']['HP'], p.props['attr']['HP_MAX'])
        self.note('entry', Counter(e.kind for e in p.entries.values()), p.props['attr']['HP'])
        expected = {i for i, r in self.rows('monster').items() if r['is_loaded']}
        self.assertLessEqual(expected, {e.serial for e in p.entries.values() if e.kind == 'Monster'})
        expected = {i for i, r in self.rows('npc').items() if r['is_loaded']
                    and r['npc_no'] not in self.tw.rows['local_npc_with_task']
                    and not (self.tw.get('npcs', r['npc_no']).get('npc_show') is not None
                             and self.tw.get('npcs', r['npc_no']).get('chang_task_1'))}
        self.assertLessEqual(expected, {e.serial for e in p.entries.values() if e.kind in ('Npc', 'BattleNpc')})
        await self.jump()
        await p.call('rpc_change_current_task', [p.props.get('tasks_data', {}).get('current_task_id', b''), b'dungeon'])
        await p.call('bot_leader_start')
        await p.barrier()
        await self.step(.1)
        self.assertIn('bot_leader_enter', p.receipts)
        self.note('order', p.order)

    async def jump(self):
        """Replay the recorded standing arc relative to this map's entrance."""
        trace = json.loads((Path(__file__).parents[1] / 'fixtures/standing_jumps.json').read_text())[0]
        p = self.peer
        start = self.clock.elapsed
        ground = trace['ground']['position']
        origin = p.raw.xyz
        initial = p.props['jump']['JP']
        for frame in trace['timeline']:
            self.clock.elapsed = start + frame['ms'] / 1000
            if 'position' in frame:
                await p.pose([x + y - z for x, y, z in zip(origin, frame['position'], ground)], p.raw.yaw)
            elif frame['rpc'] == 'rpc_jump_state_change':
                await p.call(frame['rpc'], frame['code'], list(origin), origin[1])
            else:
                await p.call(frame['rpc'], frame['code'])
            await p.barrier()
            if frame.get('code') == 305:
                self.assertLess(p.props['jump']['JP'], initial)
            await self.step()
        self.assertLess(math.dist(origin, p.raw.xyz), .01)

    def formation(self):
        # A night-stay room has its own clients and movement stream.
        return [r for r in self.party if r.peer.raw.map_no == self.peer.raw.map_no]

    async def walk(self, dest):
        p = self.peer
        group = self.formation()
        origin = p.raw.xyz
        length = math.dist(origin, dest)
        if length < .01:
            return True
        # R6 ordinary gait: 1.2 metres roughly every .24 s.
        steps = max(1, math.ceil(length / 1.2))
        duration = length / self.run_speed
        yaw = math.atan2(dest[0] - origin[0], dest[2] - origin[2])
        old = len(p.transforms)
        for index in range(1, steps + 1):
            doors = [e.number for e in p.entries.values() if e.kind == 'HeightTrapEntity']
            if any(r.prohibited('fb_move') for r in group):
                await self.step(.25)
                return False
            effects = (effect for r in group for effect in
                       r.peer.props.get('buffs_data', {}).get('oc_buffs', {}).values())
            speed_rate = min((self.tw.get('buffs', f"{fx['No']}_{fx['level']}").get('SPD_SLOW_RATE', 0)
                              for fx in effects), default=0)
            if speed_rate <= -1:
                await self.step(.25)
                return False
            self.clock.elapsed += duration / (steps * (1 + min(0, speed_rate)))
            pos = tuple(a + (b - a) * index / steps for a, b in zip(origin, dest))
            for role in group:
                await role.peer.pose(pos, yaw)
            for role in group:
                await role.peer.barrier()
            await self.step()
            if old != len(p.transforms):
                # Several effects can occupy the same entrance. The wire
                # reports the transform, never which overlapping serial won.
                matching = []
                for i in sorted(doors):
                    row = self.rows('trap').get(i, {})
                    if (row.get('type') == 6 and abs(pos[1] - row['position'][1]) <= row['height']
                            and math.dist(pos[::2], row['position'][::2]) <= row['radius']
                            and math.dist(row['chuansong_zuobiao'], p.raw.xyz) < .01):
                        matching.append(i)
                if matching:
                    self.crossings.append(matching)
                    for role in group:
                        self.assertLess(math.dist(role.peer.raw.xyz, p.raw.xyz), .01)
                        role.portals.append(matching[0])
                    self.note('portal', matching)
                else:
                    self.note('transform', p.raw.xyz)
                return False
        return True

    async def fly(self, number, row, start, dest):
        if not await self.walk(start):
            return
        group = self.formation()
        for role in group:
            p = role.peer
            data = dict(graph=role.model['navigation_fly_graph'], anim_name='qfly',
                        flag=row.get('qinggong_choice', 0), dest=list(dest))
            await p.keyword('start_local_move', space_id=p.raw.space_id)
            await p.keyword('call_other_clients', rpc_name='client_sync', args=[],
                            kwargs=dict(event=sync_event('JumpDes'), data=[data]))
            await p.call('jump_change_land_state', 0)
            await p.barrier()
        duration = math.dist(start, dest) / self.tw.get('move_speed', 1)['riding_run']
        frames = math.ceil(duration / .24)
        for i in range(1, frames + 1):
            self.clock.elapsed += duration / frames
            for role in group:
                await role.peer.pose([a + (b - a) * i / frames for a, b in zip(start, dest)])
                await role.peer.barrier()
            await self.step()
        for role in group:
            await role.peer.keyword('stop_local_move', pos=list(dest), b=True)
            await role.peer.call('jump_change_land_state', 1)
            await role.peer.barrier()
        await self.step(.1)
        for role in group:
            self.assertTrue(role.peer.transforms)
            self.assertLess(math.dist(role.peer.transforms[-1][0], dest), .01)
            role.flights.append(number)
        self.note('qfly', number)

    async def navigate(self, dest):
        origin = self.peer.raw.xyz
        choices = []
        for serial, row in self.rows('navipoint').items():
            if row.get('No') != 2 or serial in self.flights:
                continue
            a, b = row['position'], row['qinggong_coordinate']
            for start, end in ((a, b), (b, a)):
                cost = math.dist(origin, start) + math.dist(end, dest)
                if (cost < math.dist(origin, dest) and math.dist(start, dest) > math.dist(end, dest)
                        and math.dist(origin, start) < math.dist(origin, end)):
                    choices.append((math.dist(origin, start), serial, start, end))
        if choices:
            _, serial, start, end = min(choices)
            await self.fly(serial, self.rows('navipoint')[serial], start, end)
        else:
            await self.walk(dest)

    async def press(self, serial):
        p = self.peer
        token = p.prompts[serial]
        row = self.rows('trap')[serial]
        await self.step(row['jiaohu_shijian'])
        self.assertEqual(p.prompts.get(serial), token, self.where())
        await p.call('rpc_instance_press_interactive_trap', token)
        await p.barrier()
        self.assertNotIn(serial, p.prompts)
        self.buttons.append(serial)
        self.note('press', serial)
        await self.step(.1)
        event = row.get('trigger_event')
        if event and self.rows('event')[event]['No'] == dungeon_flow.MODEL_REMOVE:
            self.assertEqual(p.space.get(f'space_events_{event}'), event)

    def optional_gate(self):
        """Visit the side gates opened alongside an already pressed entrance."""
        events, traps = self.rows('event'), self.rows('trap')
        pressed = set(self.buttons)
        for number in self.peer.events:
            siblings = events.get(number, {}).get('trap_no_created', ())
            if pressed.isdisjoint(siblings):
                continue
            for serial in siblings:
                row = traps[serial]
                if (serial not in pressed and row.get('type') == 1
                        and events.get(row.get('trigger_event'), {}).get('No') == dungeon_flow.MODEL_REMOVE
                        and not any(serial in q.get('trap_id', ()) for q in self.rows('quest').values())):
                    return row['position']

    async def use(self, no):
        p = self.peer
        key = next(k for k, entry in p.props[NORMAL_BAG].items()
                   if isinstance(entry, dict) and entry.get('No') == no)
        await p.call('rpc_use_stuff', key)
        reply = await p.wait_rpc('rpc_stuff_operation_back')
        self.assertEqual(reply[1], 0, (no, reply, self.where()))
        if no in self.food:
            self.cd[no] = self.clock.elapsed + self.tw.get('stuff_items', no)['buff_time']
        else:
            self.cd[no] = self.clock.elapsed + self.tw.get('stuff_items', no)['medicine_cd']

    async def sustain(self):
        p = self.peer
        attrs = p.props['attr']
        t = self.clock.elapsed
        for food in self.food:
            if t >= self.cd.get(food, 0):
                await self.use(food)
        for name, no in (('HP', POTION), ('MP', MANA)):
            threshold = .7 if name == 'HP' and self.scene == 2126 and hasattr(self, 'healer') else .55
            if attrs[name] < attrs[name + '_MAX'] * threshold and t >= self.cd.get(no, 0):
                await self.use(no)
        worn = [item for item in p.props[equipment.WORN].values()
                if isinstance(item, dict) and 'durability' in item]
        if any(item['durability'] <= 100 for item in worn):
            await p.call('equip_repair', b'', equip_repair.SPECIAL, True)
            reply = await p.wait_rpc('rpc_equip_studio')
            self.assertEqual(reply[1], 0, reply)

    def opening(self, mob):
        """Use the last visible wind-up and public recast time to plan a safe tap."""
        if mob.wire in self.edge_threats:
            for when, caster, args in reversed(self.peer.hostile_casts[-8:]):
                if caster != mob.wire:
                    continue
                delay = self.tw.get('skill', f'{args[1]}_1').get('common_cd', 0)
                left = when + delay - self.clock.elapsed
                if left > 0:
                    return left
                break
        return math.inf

    def animation_time(self, sid):
        row = self.tw.get('skill', f'{sid}_1')
        clip = dungeon_cues.timeline(row.get('skill_id') or sid, self.model_id)
        return clip.get('min_duration') or clip['end']

    async def cast(self, sid, targets, *, opponent=None, opener=None):
        p = self.peer
        opener = opener or sid
        eid = targets[0]
        xyz, yaw = list(p.raw.xyz), p.raw.yaw
        self.tid += 1
        tid = self.tid
        await p.call('combat_skill_begin', [yaw, xyz, b'', 0, eid, b'', 0, 1, sid, tid, [], b'', []])
        await p.barrier()
        ok = p.take('rpc_combat_skill_begin_succ')
        if not ok:
            self.fail((sid, self.where(), p.inbox[-3:], self.last_rejections()))
        self.assertEqual(ok[-1][0]['skill_tid'], tid)
        self.skills_used[sid] += 1
        skill = self.tw.get('skill', f'{sid}_1')
        source = skill.get('skill_id') or sid
        clip = dungeon_cues.timeline(source, self.model_id)
        previous = 0.
        main = skill.get('main_skill') or sid
        interrupted = False
        field_number = 0
        for at, kind, key in clip['events']:
            if at > previous:
                await self.step(at - previous)
            previous = at
            if self.controlled() and not skill.get('decontrol') == 1:
                interrupted = True
                break
            if kind == dungeon_cues.HIT:
                await p.call('combat_hit', tid + 1, [sid, int(key), xyz, yaw, [[w] for w in targets], eid],
                             dict(client_hit_ts=0, discard_entities_data=[]))
            if kind == dungeon_cues.MAGIC:
                field_number += 1
                await p.call('combat_magic_field', [b'', int(key), 1, b'', b'', b'', b'', b'', eid, b'',
                                                    f'create_{field_number}'.encode(), yaw, xyz, sid, b''])
        # For a tap attack, respect the animation's minimum interval. Let
        # support animations finish or be interrupted by real incoming control.
        end = clip.get('min_duration', previous) if main == BASIC else clip.get('end', previous)
        if not interrupted and end > previous:
            await p.barrier()
            await self.step(end - previous)
        # SkillBase:134–185 changes the combo without clearing its owner.
        # Only continue if the actual target survived and there is time to
        # finish the next animation before a visible threat. Never re-use
        # the original multi-target list after another actor has died.
        follow = skill.get('combo')
        if (opponent and follow and not interrupted and not self.controlled()
                and opponent.guid in p.entries and opponent.hp
                and math.dist(opponent.xyz, p.raw.xyz) <= skill['attack_distance_horizontal']
                and not p.hostile_casts[self.reacted:]
                and self.opening(opponent) >= self.animation_time(follow)):
            return await self.cast(follow, [eid], opponent=opponent, opener=opener)
        # SkillBase.clear:214–237 sends the original skill and one cooldown,
        # even if the last input was interrupted before its hit.
        await p.call('rpc_combat_skill_end', [opener, 0, tid + 1])
        await p.keyword('combat_skill_start_cd', skill_id=[opener])
        await p.barrier()
        self.cd[main] = self.clock.elapsed + self.tw.get('skill', f'{main}_1')['cd']
        if interrupted:
            await self.step(max(.1, skill.get('common_cd', 0)))
        return not interrupted

    def prohibited(self, field):
        visible = self.peer.props.get('buffs_data', {})
        return any(
            self.tw.rows['buffs'].get(f"{buff['No']}_{buff['level']}", {}).get(field)
            for buff in visible.get('oc_buffs', {}).values())

    def controlled(self):
        return self.peer.props.get('buffs_data', {}).get('control') or self.prohibited('fb_skill')

    def last_rejections(self):
        path = self.root / 'logs/protocol.jsonl'
        return [(r.get('event'), r.get('reason')) for line in path.read_text().splitlines()[-200:]
                if (r := json.loads(line)).get('reason')][-5:]

    def aggro(self):
        enemies = self.peer.living({k.encode() if isinstance(k, str) else k
                                    for k in self.peer.props.get('reverse_aggro_table', {})})
        # Some hostile mechanisms (e.g. the moving shadow) have aggro
        # without a selectable body. They remain active and can still attack.
        return [m for m in enemies if self.tw.get('monsters', m.number).get('is_able_choosed', 1)]

    @staticmethod
    def stand_off(origin, target, distance):
        dx, dz = origin[0] - target[0], origin[2] - target[2]
        span = math.hypot(dx, dz)
        if not span:
            return target
        return (target[0] + dx * distance / span, target[1], target[2] + dz * distance / span)

    def clear_arc(self, center, width, *, line=False):
        """Find a reachable point on the attack ring clear of known ground effects."""
        origin = self.peer.raw.xyz
        dx, dz = origin[0] - center[0], origin[2] - center[2]
        distance = math.hypot(dx, dz)
        if distance <= width:
            return
        radius = self.tw.get('skill', f'{BASIC}_1')['attack_distance_horizontal'] - .08
        angle = math.atan2(dx, dz)
        delta = math.asin(width / radius) if line else 2 * math.asin(width / (2 * radius))
        self.markers = [(end, x, z, r) for end, x, z, r in self.markers if end > self.clock.elapsed]
        for extra in range(6):
            for sign in (1, -1):
                theta = angle + sign * (delta + extra * .12)
                x = center[0] + radius * math.sin(theta)
                z = center[2] + radius * math.cos(theta)
                if all(math.hypot(x-u, z-v) > r + .5 for _, u, v, r in self.markers):
                    return x, origin[1], z

    async def evade(self, mob):
        """Back out of an announced rectangle, circle or fan at ordinary run speed."""
        p = self.peer
        if self.prohibited('fb_move') or self.controlled():
            return False
        # Some warnings have an AOI actor but no animation cue. The actual
        # field pose is fixed even when the boss turns for a later attack.
        for e in list(p.entries.values()):
            if (e.kind != 'MagicFieldEntity' or e.wire in self.avoided
                    or e.data.get('owner_id') != mob.wire):
                continue
            field = self.tw.get('magic_fields', f"{e.number}_{e.data['level']}")
            if field.get('movement') != 1 or not field.get('width') or not field.get('length'):
                continue
            ahead = math.sin(e.yaw), math.cos(e.yaw)
            side = ahead[1], -ahead[0]
            dx, dz = p.raw.xyz[0]-e.xyz[0], p.raw.xyz[2]-e.xyz[2]
            front = dx*ahead[0] + dz*ahead[1]
            across = dx*side[0] + dz*side[1]
            margin = self.model['cap_box'][0]
            width = field['width'] * .5 + margin
            if not (-margin <= front <= field['length'] + margin and abs(across) <= width):
                continue
            remaining = e.data['create_time'] + field.get('delay_settlement', 0) - self.clock.time()
            shift = math.copysign(width + .55 - abs(across), across)
            if remaining <= abs(shift) / self.run_speed:
                continue
            dest = (p.raw.xyz[0] + shift*side[0], p.raw.xyz[1], p.raw.xyz[2] + shift*side[1])
            dest = self.stand_off(dest, mob.xyz, self.tw.get('skill', f'{BASIC}_1')['attack_distance_horizontal'] - .08)
            if (abs((dest[0]-e.xyz[0])*side[0] + (dest[2]-e.xyz[2])*side[1]) <= width
                    or math.dist(dest, p.raw.xyz) > remaining * self.run_speed):
                continue
            if await self.walk(dest):
                self.avoided.add(e.wire)
                self.dodges += 1
            return True
        recent = p.hostile_casts[self.reacted:]
        self.reacted = len(p.hostile_casts)
        for when, caster, args in reversed(recent):
            if caster != mob.wire or len(args) < 7:
                continue
            _, sid, _, _, _, variant, pos = args[:7]
            clip = dungeon_cues.monster_clip(self.tw, mob.number, sid, variant=variant)
            if not clip:
                continue
            for ts, kind, name in clip['events']:
                if kind == dungeon_cues.MAGIC and sid in self.danger and len(self.party) == 1:
                    # Stationary effects centred on the target's position.
                    # Wait for the cast, then sidestep around the boss, away
                    # from the ground marker, without changing the attack range.
                    field = max(self.danger[sid], key=lambda row: row['radius'])
                    radius = field['radius']
                    delay = field.get('delay_settlement', 0)
                    if (field.get('interval', 0) >= field.get('lifetime', 0)
                            and delay < (radius + .5) / self.run_speed):
                        continue
                    if radius + 1 >= self.tw.get('skill', f'{BASIC}_1')['attack_distance_horizontal']:
                        continue
                    if (wait := when + ts - self.clock.elapsed) >= 0:
                        await self.step(wait + .02)
                    # Wait for the server's actual landing, including any
                    # flight. A carrier is neither a ground marker nor a hit.
                    marker = None
                    while self.clock.elapsed <= when + ts + 1.5:
                        marker = next((e for e in p.entries.values() if e.kind == 'MagicFieldEntity'
                                       and e.number == field['no'] and e.data.get('owner_id') == mob.wire
                                       and e.data.get('create_time', 0) >= self.clock.epoch + when - .05), None)
                        if marker or self.controlled():
                            break
                        await self.step(.1)
                    if self.controlled():
                        return False
                    if not marker:
                        continue
                    x, _, z = marker.xyz
                    self.markers.append((self.clock.elapsed + marker.data['lifetime'], x, z, radius))
                    dest = self.clear_arc(pos, radius + 1)
                    if dest and await self.walk(dest):
                        self.dodges += 1
                    return True
                if kind != dungeon_cues.HIT:
                    continue
                point = self.tw.rows['hit_points'].get(f"{sid}_1_{name.split(':')[0]}")
                if not point or point.get('center_type') != 1 or point.get('area_type') not in (2, 3, 4):
                    continue
                reach = (point.get('length') or point.get('radius') or 0) + point.get('offset', (0,))[-1]
                distance = math.hypot(pos[0]-p.raw.xyz[0], pos[2]-p.raw.xyz[2])
                retreat = reach + self.model['cap_box'][0] + .12
                remaining = when + ts - self.clock.elapsed
                if 0 < retreat - distance < self.run_speed * ts and retreat - distance <= 3.:
                    self.edge_threats.add(mob.wire)
                if (point['area_type'] == 3 and point.get('width') and retreat > distance + 3
                        and 0 < remaining and distance > point['width'] / 2 + .6):
                    width = point['width'] / 2 + self.model['cap_box'][0] + .04
                    dest = self.clear_arc(pos, width, line=True)
                    if dest and math.dist(p.raw.xyz, dest) < self.run_speed * remaining:
                        if await self.walk(dest):
                            self.dodges += 1
                        return True
                if not 0 < retreat - distance < self.run_speed * remaining or retreat - distance > 3.:
                    continue
                origin = p.raw.xyz
                dest = self.stand_off(origin, (pos[0], origin[1], pos[2]), retreat)
                if await self.walk(dest):
                    await self.step(max(0, when + ts - self.clock.elapsed) + .03)
                    self.dodges += 1
                    if self.debug_battle:
                        self.note('evade', sid, retreat, ts, 'before', round(distance, 2))
                    if not self.controlled():
                        reach = self.tw.get('skill', f'{BASIC}_1')['attack_distance_horizontal']
                        await self.walk(self.stand_off(origin, pos, reach - .08)
                                        if abs(reach + self.model['cap_box'][0] + .12 - retreat) < .05
                                        else origin)
                return True
        return False

    async def portal(self, mob):
        """Use a visible doorway at a boss approach. Confirm the exact warp on the wire."""
        p, traps = self.peer, self.rows('trap')
        numbers = self.tw.get('fuben_rewards', self.scene)['boss_no']
        placements = [r for r in self.rows('monster').values() if r['monster_no'] in numbers]
        doors = []
        tried = {n for group in self.crossings for n in group}
        for entity in p.entries.values():
            if entity.kind != 'HeightTrapEntity' or entity.number in tried:
                continue
            door = traps.get(entity.number, {})
            if door.get('type') != 6:
                continue
            if 'boss_id' in door:
                if door['boss_id'] != mob.number:
                    continue
            else:
                # Two serials may share a single doorway and landing.
                dest = door['chuansong_zuobiao']
                nearest = min(math.dist(r['position'], dest) for r in placements)
                if not any(r['monster_no'] == mob.number and math.dist(r['position'], dest) == nearest
                           for r in placements):
                    continue
            doors.append(door)
        if not doors:
            return False
        door = min(doors, key=lambda d: math.dist(mob.xyz, d['chuansong_zuobiao']))
        if await self.walk(door['position']):
            self.fail(('unresponsive portal', door['serial_id'], self.where()))
        return True

    async def fight(self, enemies):
        p = self.peer
        mob = min(enemies, key=lambda m: math.dist(m.xyz, p.raw.xyz))
        if mob.wire != self.stamped:
            self.note('target', mob.serial, mob.number, mob.hp, 'hp', p.props['attr']['HP'], 'casts', self.tid)
            self.stamped = mob.wire
            await p.call('combat_change_target', mob.wire)
            await p.barrier()
            self.assertEqual(p.props['combat']['target_id'], mob.wire)
        if self.controlled():
            await self.step(.25)
            return
        template = self.tw.get('monsters', mob.number)
        boss = template.get('base_type') == 'BOSS'
        if boss and not self.aggro() and await self.portal(mob):
            return
        if boss:
            await self.evade(mob)
            if self.controlled():
                return
        span = math.dist(mob.xyz, p.raw.xyz)
        reach = self.tw.get('skill', f'{BASIC}_1')['attack_distance_horizontal']
        if span > reach or abs(p.raw.xyz[1] - mob.xyz[1]) > 1.7:
            await self.sustain()
            dest = (self.stand_off(p.raw.xyz, mob.xyz, reach - .08)
                    if boss and template.get('run_move_speed') else mob.xyz)
            if span > 17:
                await self.navigate(dest)
            else:
                await self.walk(dest)
            return
        await self.sustain()
        attrs = p.props['attr']
        # The normal slot switches from reviving a dead friend to healing
        # the caster. The client sends the selected skill directly.
        if (boss and self.clock.elapsed >= self.cd.get(RENEW, 0)
                and attrs['MP'] >= self.tw.get('skill_dmg', f'{RENEW}_{level_cap.HARD_CAP}')['MP']):
            mode, number = self.tw.get('skill', f'{RENEW}_1')['skill_change_on_start']
            self.assertEqual(mode, 3)
            if self.opening(mob) >= self.animation_time(number):
                if await self.cast(number, [p.raw.entity.id]):
                    self.assertIn('3019', p.props['buffs_data']['oc_buffs'])
                    self.assertNotIn('3036', p.props['buffs_data']['oc_buffs'])
                return
        stacks = p.props.get('buffs_data', {}).get('oc_buffs', {}).get('3168196', {}).get('charge_level', 0)
        power = self.tw.get('buffs', '3168196_1')
        boost = boss and stacks < len(power['buff_level_coefficient']) and p.props['combat']['in_battle']
        if (boost or attrs['HP'] < attrs['HP_MAX'] * .85) and self.clock.elapsed >= self.cd.get(HEAL, 0):
            if (attrs['MP'] >= self.tw.get('skill_dmg', f'{HEAL}_{level_cap.HARD_CAP}')['MP']
                    and self.opening(mob) >= self.animation_time(HEAL)):
                await self.cast(HEAL, [p.raw.entity.id])
                return
        sid = BASIC
        if self.clock.elapsed < self.cd.get(BASIC, 0):
            await self.step(self.cd[BASIC] - self.clock.elapsed)
        if boss and not self.controlled():
            await self.evade(mob)
        if '3003' in p.props.get('buffs_data', {}).get('oc_buffs', {}):
            sid = self.tw.get('buffs', '3003_1')['skill_replace'][1]
        if (window := self.opening(mob)) < self.animation_time(sid):
            await self.step(window + .01)
            return
        # Aim the rectangle from the last accepted pose. The server independently
        # checks collision, height, range, ownership and the per-cast cue.
        target = mob.xyz
        yaw = math.atan2(target[0] - p.raw.xyz[0], target[2] - p.raw.xyz[2])
        await p.pose(p.raw.xyz, yaw, moving=False)
        point = self.tw.get('hit_points', '301_1_30101')
        group = [mob.wire]
        for other in p.entries.values():
            if other.kind != 'Monster' or not other.hp or other.wire == mob.wire:
                continue
            if not self.tw.get('monsters', other.number).get('is_able_choosed', 1):
                continue
            dx, dy, dz = (a-b for a, b in zip(other.xyz, p.raw.xyz))
            along = dx*math.sin(yaw) + dz*math.cos(yaw) - point['offset'][-1]
            side = abs(dx*math.cos(yaw) - dz*math.sin(yaw))
            if (0 <= along <= point['length'] and side <= point['width'] / 2
                    and point['height'][1] < dy < point['height'][0]):
                group.append(other.wire)
        before = mob.hp
        if self.controlled():
            return
        if mob.guid not in p.entries or not mob.hp:
            return
        if not await self.cast(sid, group, opponent=mob if boss else None):
            return
        if boss and mob.hp and mob.guid in p.entries:
            await self.evade(mob)
        await self.step(.1)
        self.assertLess(mob.hp, before, (mob.number, self.where(), self.last_rejections() if mob.hp == before else []))
        if self.tid % 100 == 0 or self.debug_battle and boss and self.tid % 10 == 0:
            self.note('fighting', self.tid, mob.number, mob.hp, 'player hp', p.props['attr']['HP'],
                      'dodges', self.dodges, 'stacks', stacks, 'skill', sid, 'damage', before - mob.hp)

    def choose_room(self, rooms):
        return next(i for i, (state, ids) in rooms.items() if state == 1 and not ids)

    async def dialogue(self, params):
        p = self.peer
        who = next(e for e in p.entries.values() if e.kind in ('BattleNpc', 'Npc')
                   and e.serial == params['npc_sid'])
        request = dict(npc_id=who.wire, npc_no=who.number)
        await p.call('chat_with_npc_begin', request)
        await p.call('chat_with_npc_end', request)
        self.note('dialog', who.number)
        if p.raw.map_no == self.scene:
            await p.call('space_wanfa_yesu_get_house_status')
            ok, rooms = await p.wait_rpc('rpc_space_wanfa_yesu_get_house_status_back')
            self.assertTrue(ok)
            room = self.choose_room(rooms)
            await p.call('space_wanfa_yesu_try_enter_house', room)
            ok, info = await p.wait_rpc('rpc_space_wanfa_yesu_enter_house_back')
            self.assertTrue(ok)
            self.assertIn(p.raw.entity.id, info[room][1])
            dest = self.tw.get('subspace_options', 1)[f'room{room}_no']
        else:
            await p.call('subspace_back_parent_space')
            dest = self.scene
        await self.arrive(dest)
        if dest == self.scene:
            # Both solo and party runs leave after all occupied rooms clear.
            # The child cannot handle an unscoped parent sound. Read it once
            # on return, alongside the owner's actual weather properties.
            events = self.rows('event')
            for gate in events.values():
                if gate['No'] != dungeon_flow.DETECT_GAMEPLAY:
                    continue
                for n in gate.get('next_event', ()):
                    row = events[n]
                    if row['No'] == dungeon_flow.SOUND:
                        self.assertEqual(p.events.count(n), 1)
                        self.assertEqual(p.space.get(f'space_events_{n}'), n)
                    elif row['No'] == dungeon_flow.WEATHER:
                        self.assertEqual(p.props['weather']['current_weather'], row['weather_id'])
                    elif row['No'] == dungeon_flow.CHANGE_TIME:
                        self.assertEqual(p.props['weather']['fuben_shichen'], row['change_time'])

    async def light(self, point):
        p = self.peer
        source = text(point.number)
        change = self.tw.get('com_change', source)
        way = change['change_way_1'][0][0]
        state = change['change_state_id'][0]
        await p.call('rpc_interactcom_change_state', point.wire, state, {'way_id': way, 'stuff_id': 0})
        self.assertEqual(await p.wait_rpc('rpc_interactcom_change_state_back'), [0])
        await self.step(change['change_wait_time_1'][0][0] + .1)
        self.assertEqual(text(point.number), f"{source.split('_')[0]}_{state}")
        self.opens.append(point.serial)
        self.note('fire', point.serial)

    async def collect(self, chest):
        p = self.peer
        if math.dist(chest.xyz, p.raw.xyz) > .5:
            await self.walk(chest.xyz)
            return
        cfg = self.tw.get('components', text(chest.number))
        collection = self.tw.get('collection_stuffs', cfg['collect_stuff_no'])
        await p.call('rpc_interactcom_collect', chest.wire, b'-1')
        self.assertEqual(await p.wait_rpc('rpc_interactcom_collect_back'), [0])
        await self.step(collection['duration'] + .1)
        self.assertEqual(await p.wait_rpc('rpc_interactcom_finish_collect_back'), [0])
        self.chests.append(chest.serial)
        self.note('chest', chest.serial)

    def check_ledger(self, bosses):
        """Check the character's own rows on a second, read-only connection."""
        path = self.config.database.resolve()
        self.assertTrue(path.is_relative_to(self.root.resolve()))
        with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as db:
            owner = IdCodec(self.config.id_format).parse(self.peer.raw.entity.id)
            [(document,)] = db.execute('SELECT document FROM sync_state WHERE entity=?', (owner,)).fetchall()
            saved = _unpack(json.loads(document))
            self.assertEqual(saved['instance_data']['finished_inst_no'][self.scene],
                             self.peer.props['instance_data']['finished_inst_no'][self.scene])
            counts = saved['drop_ascrip_data']['num_map']
            for boss in bosses:
                key = dungeon.counter_key(self.tw, self.scene, boss)
                self.assertEqual(counts.get(key), 1, (self.scene, boss, key))
            rows = db.execute("SELECT operation, delivered FROM sync_results "
                              "WHERE entity=? AND (operation LIKE 'dungeon:boss:%' OR operation LIKE 'dungeon:clear:%')",
                              (owner,))
            space = self.space_id.hex()
            expected = [(f'dungeon:boss:{space}:drop_{n}', 1) for n in bosses]
            self.assertCountEqual(rows.fetchall(), [*expected, (f'dungeon:clear:{space}', 1)])
            mail = db.execute("SELECT count(*) FROM character_emails WHERE source = 'dungeon' "
                              "AND character_id=? AND idempotency_key=?",
                              (owner.hex(), f'dungeon:{space}:{owner.hex()}:clear')).fetchone()[0]
            self.assertEqual(mail, 1)

    def verify_objectives(self, graph, route):
        """Apply the mini task panel's name and tag lookups to actual replies."""
        labels = {r['tag'] for k, r in self.rows('trap').items() if r.get('name')
                  and 'tag' in r and k not in graph['inactive_traps']}
        observed = set()
        for scene, targets in self.peer.objectives['trap_target']:
            if scene != self.scene:
                continue
            for tag, (done, goal) in targets.items():
                self.assertIn(tag, labels, (scene, tag))
                self.assertTrue(0 <= done <= goal and goal > 0)
                observed.add(tag)
        self.assertEqual(observed, labels)
        # DungeonKillRequest groups equal display names. A partial wave
        # must not show all placements as required, even on an overkill.
        def display(number):
            return self.tw.get('monsters_show', number)['name']

        for key in route['events']:
            row = self.rows('event')[key]
            watched = row.get('monsters_id_detected', ())
            if (row['No'] != dungeon_flow.WAIT_KILL or row.get('effective_scene')
                    or row.get('number_killed', len(watched)) >= len(watched)):
                continue
            names = {display(self.rows('monster')[s]['monster_no']) for s in watched}
            if len(names) != 1:
                continue  # Distinct twin names are checked against their shared payout.
            quota = row['number_killed']
            shown = []
            for scene, targets in self.peer.objectives['monster_target']:
                if scene != self.scene:
                    continue
                group = [pair for n, pair in targets.items() if display(n) in names]
                if group:
                    shown.append(tuple(map(sum, zip(*group))))
            self.assertTrue(shown)
            self.assertTrue(all(0 <= done <= goal == quota for done, goal in shown), shown)
            self.assertEqual(shown[-1], (quota, quota))

    def verify_fights(self, bosses):
        p = self.peer
        by_number = {}
        for scene, kind, serial, number, wire in p.created:
            if scene == self.scene and kind == 'Monster':
                by_number.setdefault(number, set()).add(wire)
        events = self.rows('event')
        for number in bosses:
            # A single award can be gated on the death of any one sibling.
            group = {number}
            for event in events.values():
                if (event['No'] == dungeon_flow.WAIT_KILL and event.get('number_killed') == 1
                        and any(events[n].get('corresponding_boss_id') == number
                                for n in event.get('next_event', ()))):
                    group.update(self.rows('monster')[s]['monster_no'] for s in event['monsters_id_detected'])
            self.assertTrue(group & p.battles, (group, p.battles))
            seen = set().union(*(by_number.get(n, set()) for n in group))
            self.assertTrue(seen & p.kills & p.hits.keys(), (self.scene, group, by_number.keys()))
            for wire in seen:
                hp, maximum = p.initial_hp[wire]
                self.assertEqual(hp, maximum)
                self.assertGreater(hp, 0)
        self.assertGreater(len(p.kills), len(bosses))
        self.assertTrue(p.hostile_casts, self.where())
        self.assertGreater(p.receipts['rpc_skill_notify'], 0, self.where())
        self.assertFalse(any(k.startswith('boss_in_battle_') for k in p.space), self.where())
        self.assertEqual(p.receipts['rpc_combat_skill_begin_succ'], self.tid)
        self.assertEqual(p.receipts['rpc_combat_skill_begin_error'], 0)
        self.assertEqual(p.receipts['rpc_combat_skill_begin_report_in_cd'], 0)

    async def store_loot(self, keep=None):
        """Free slots in the most crowded tabs by banking unopened loot."""
        p = self.peer
        page = p.props[BANK][0]
        candidates = []
        for tab in SOURCES:
            items = p.props.get(tab, {})
            if not items.get('capacity'):
                continue
            keys = [k for k, v in items.items() if k != keep and isinstance(v, dict)
                    and v.get('No') and self.tw.rows['stuff_item_no_to_type'].get(
                        v['No'], {}).get('stuff_type') not in (4, 3102)]
            candidates.extend(((i + 1) / items['capacity'], k) for i, k in enumerate(keys))
        free = page['capacity'] - sum(isinstance(v, dict) for v in page.values())
        self.assertGreater(free, 0)
        store = [k for _, k in sorted(candidates, reverse=True)[:free]]
        self.assertTrue(store)
        await p.call('bank_store_all', 0, store)
        reply = await p.wait_rpc('rpc_bank')
        self.assertEqual([text(reply[0]), reply[1]], ['store', 0], reply)
        await p.barrier()
        self.note('storage', len(store))

    async def claim_bonus(self, number):
        p = self.peer
        await p.call('rpc_email_pull_emails', mail.SYS_EMAIL, 0, mail.PULL_EMAIL_NUM_LIMIT)
        result, letters, category, offset = await p.wait_rpc('rpc_email_pull_emails_back')
        self.assertEqual((result, category, offset), (0, mail.SYS_EMAIL, 0))
        matching = [r for r in letters if not r['info'].get('is_re')
                    and dict(r['info'].get('reward', {}).get('stuffs', ())).get(number) == 1]
        self.assertEqual(len(matching), 1, ('missing bonus', self.scene, number, len(letters)))
        eid = matching[0]['eid']
        await self.store_loot()
        await p.call('rpc_email_receive_email_reward', category, eid)
        self.assertEqual(await p.wait_rpc('rpc_email_receive_email_reward_back'), [0, category, eid])
        await p.barrier()
        self.note('mail', number)

    async def open_bonus(self):
        """Open the actual delivered box after returning to the original map."""
        p = self.peer
        number = clear_box(self.tw, self.scene)
        bag = destination(self.tw, number)
        def boxes():
            return [k for k, v in p.props[bag].items() if isinstance(v, dict) and v.get('No') == number]
        if not boxes():
            await self.claim_bonus(number)
        self.assertEqual(len(boxes()), 1, number)
        key, = boxes()
        held = dict(p.props[bag][key])
        before = dict(p.props.get('character', {}).get('character_values', {}))
        await p.call('rpc_use_stuff_multi', key, 1)
        result = await p.wait_rpc('rpc_stuff_operation_back')
        if result[1] == 30:
            # Fresh characters can collect enough drops to fill a tab.
            # Verify that failure was atomic, store other items and use the
            # very same box. Never delete an item or enlarge a test bag.
            self.assertEqual(p.props[bag][key], held)
            self.assertEqual(p.props.get('character', {}).get('character_values', {}), before)
            await self.store_loot(key)
            await p.call('rpc_use_stuff_multi', key, 1)
            result = await p.wait_rpc('rpc_stuff_operation_back')
        self.assertEqual(result[:2], [1, 0], (number, result))
        await p.barrier()
        self.assertNotIn(key, p.props[bag])
        return number

    async def finish(self):
        scene, p = self.scene, self.peer
        bosses = self.tw.get('fuben_rewards', scene)['boss_no']
        graph = inspect(self.tw.rows, scene)
        child = next((m for m, _ in p.teleports if m != scene), None)
        route, = [r for r in graph['scenarios'] if r['room'] == child]
        self.assertTrue(route['over'])
        self.assertEqual(set(route['quests']), set(p.stages), (p.stages, graph['unassigned_quests']))
        self.verify_objectives(graph, route)
        if any(row['No'] == dungeon_flow.OPEN_GAMEPLAY for row in self.rows('event').values()):
            self.assertIn(child, self.tw.get('scene_info', scene)['child_ins_no'])
            self.assertEqual(p.receipts['rpc_space_wanfa_yesu_enter_house_back'], 1)
            self.assertTrue(any(m == child and kind == 'Monster' and wire in p.kills
                                for m, kind, _, _, wire in p.created))
            local = [wire for m, kind, _, _, wire in p.created if m == child and kind == 'Monster']
            self.assertEqual(len(local), sum(bool(r.get('is_loaded')) for r in
                                             self.tw.rows[f'spaces.s{child}.monster'].values()))
            self.assertLessEqual(set(local), p.kills)
        chests = [serial for m, kind, serial, no, _ in p.created if kind == 'InteractComEntity'
                  and self.tw.get('components', text(no)).get('collect') and m in (child, scene)]
        self.assertCountEqual(self.chests, set(chests))
        self.assertCountEqual(self.flights, [i for i, r in self.rows('navipoint').items() if r['No'] == 2])
        self.assertCountEqual(self.buttons, [i for i, r in self.rows('trap').items()
                                             if r.get('type') == 1 and i not in graph['inactive_traps']])
        created_doors = {n for m, kind, _, n, _ in p.created if m == scene and kind == 'HeightTrapEntity'
                         and self.rows('trap')[n].get('type') == 6}
        self.assertEqual(created_doors, set(route['portals']))
        self.assertTrue(self.portals, (scene, p.transforms))
        for n, row in self.rows('event').items():
            if row.get('tele_des') is not None:
                self.assertEqual(p.events.count(n), 1)
                self.assertTrue(any(math.dist(xyz, row['tele_des']) < .01 for xyz, _ in p.transforms))
        self.assertCountEqual(self.opens, [i for i, row in self.rows('interactPointStuff').items()
                                           if 6 in row.get('ai_mode', ())])
        self.assertEqual(p.take('rpc_instance_get_email_reward'), [[scene]])
        self.assertGreater(p.props['instance_data']['finished_inst_no'][scene], 1)
        end, = (i for i, row in self.rows('event').items() if row['No'] == dungeon_flow.OVER)
        key = f'forsee_space_events_{end}'
        await self.step(.1)
        self.assertIn(key, p.space)
        self.assertEqual(set(p.space[key]), {'delay', 'time'})
        self.assertGreater(p.space[key]['delay'], 0)
        if len(self.party) > 1:
            await self.battle.check_stats()
        for role in self.party:
            if role is not self:
                self.assertEqual(role.peer.take('rpc_instance_get_email_reward'), [[scene]])
                self.assertEqual(set(role.peer.stages), set(p.stages))
                self.assertIn(key, role.peer.space)
                self.assertEqual(role.flights, self.flights)
                self.assertEqual(role.portals, self.portals)
            role.verify_fights(bosses)
            self.assertEqual(role.peer.deaths, 0, role.where())
            role.check_ledger(bosses)
        clear_time = self.clock.elapsed
        # TW closes the countdown on the final space event. Send a normal
        # quit before the following frame would auto-evacuate idle players.
        await self.step(p.space[key]['time'] + p.space[key]['delay'] - self.clock.time() + .05)
        for role in self.party:
            p = role.peer
            await p.wait_for(lambda: p.space.get(f'space_events_{end}') == end, desc='final OVER event')
            self.assertEqual(p.space.get(f'space_events_{end}'), end)
            self.assertNotIn(key, p.space)
            self.assertEqual(p.raw.map_no, scene)
        await asyncio.gather(*(role.peer.call('apply_quit_space') for role in self.party))
        for role in self.party:
            p = role.peer
            await role.arrive(self.start_map)
            self.assertFalse(p.props['space_data'].get('fuben_info'))
            self.assertFalse(p.space.get('fuben_info'))
            await p.wait_for(lambda: not p.props.get('weather', {}).get('fuben_shichen'), desc='home time')
            self.assertNotIn('quest_no', p.space)
            self.assertFalse(p.space.get('trap_target'))
            self.assertFalse(p.space.get('monster_target'))
            self.assertFalse(p.prompts)
            private = {wire for m, kind, _, _, wire in p.created if m in (scene, child)
                       and kind in ('Monster', 'Npc', 'BattleNpc', 'HeightTrapEntity', 'InteractComEntity')}
            self.assertLessEqual(private, p.gone)
            self.assertEqual(p.receipts['rpc_instance_get_email_reward'], 1)
            role.check_ledger(bosses)
            bonus = await role.open_bonus()
        p = self.peer
        self.assertFalse(self.audit.rejections)
        events, relocations = self.audit.events, self.audit.relocations
        if len(self.party) > 1:
            self.assertTrue(self.config.draft_kill_rewards)
            self.assertEqual(events['damage_component_unavailable'], 0)
        self.assertEqual(events['skill_begin'], sum(r.tid for r in self.party))
        self.assertGreaterEqual(events['jump_settled'], 1)
        if child:
            self.assertEqual(events['npc_dialog'], 4 * len(self.party))
        self.assertEqual(relocations['dungeon_portal'], sum(len(r.portals) for r in self.party))
        self.assertEqual(relocations['navigation_flight'], sum(len(r.flights) for r in self.party))
        self.assertEqual(relocations['dungeon_event'], len(self.party) * sum(bool(r.get('tele_des'))
                            for r in self.tw.rows[f'spaces.s{scene}.event'].values()))
        first_health = {n: p.initial_hp[wire][0] for m, kind, _, n, wire in p.created
                        if m == scene and kind == 'Monster' and n in bosses}
        defeated = sorted({n for m, kind, _, n, wire in p.created if m == scene and kind == 'Monster'
                           and n in p.battles and wire in p.kills})
        record = dict(scene=scene, seconds=round(clear_time, 2), initial=self.initial,
                      creates=Counter(kind for _, kind, *_ in p.created), removals=len(p.gone),
                      quests=list(dict.fromkeys(p.stages)), kills=len(p.kills), bosses=bosses,
                      boss_hp=first_health, defeated=defeated, attacks=self.tid, skills=self.skills_used,
                      omitted_elements=events['damage_component_unavailable'],
                      hits=sum(p.hits.values()), hostile=len(p.hostile_casts),
                      notices=p.receipts['rpc_skill_notify'], evades=self.dodges, steps=p.frame,
                      buttons=self.buttons, portals=self.portals, doorways=sorted(created_doors),
                      crossings=self.crossings,
                      warps=relocations['dungeon_event'],
                      qfly=self.flights, fires=self.opens, chests=self.chests, room=child,
                      over=end, exit=p.raw.map_no, clears=len(self.party), bonus=bonus,
                      claimed=p.receipts['rpc_email_receive_email_reward_back'],
                      corrections=self.server.counters['position_corrections'], deaths=p.deaths,
                      rejected_moves=self.server.counters['rejected_moves'], jumps=events['jump_settled'],
                      jump_recoveries=events['jump_recovery'], npc_dialogs=events['npc_dialog'])
        if len(self.party) > 1:
            record.update(casts={r.peer.props['base']['school']: r.skills_used for r in self.party},
                          real_seconds=round(time.perf_counter() - self.started, 2),
                          combat_cue_rejected=events['combat_cue_rejected'], avatar_died=events['avatar_died'],
                          rejections=sum(self.audit.rejections.values()), **self.battle.stats)
            print('party', json.dumps(record, ensure_ascii=False), flush=True)
        self.note('verified', json.dumps(record, ensure_ascii=False))
        if report := os.environ.get(self.report_environment):
            with open(report, 'a', encoding='utf-8') as out:
                print(json.dumps(record, ensure_ascii=False), file=out)

    async def play(self, scene):
        await self.enter(scene)
        await self.drive(scene)
        await self.finish()

    async def drive(self, scene):
        p = self.peer
        deadline = self.tw.get('scene_info', scene)['duration']
        previous = None
        last_progress = 0
        while not p.receipts['rpc_instance_get_email_reward']:
            stamp = (len(p.events), len(p.stages), len(p.kills), sum(p.hits.values()),
                     len(self.opens), len(self.buttons), len(self.flights), len(p.teleports))
            if stamp != previous:
                previous, last_progress = stamp, self.clock.elapsed
            self.assertLess(self.clock.elapsed, deadline, self.where())
            self.assertLess(self.clock.elapsed - last_progress, 120, (self.where(), self.last_rejections()
                           if self.clock.elapsed - last_progress > 100 else []))
            op, data = p.order or (None, {})
            enemies = p.living(data.get('ID', [])) if op == 'start_kill_monsters' else []
            threats = self.aggro()
            fire = next((e for e in p.entries.values() if e.kind == 'InteractComEntity'
                         and self.tw.rows['com_change'].get(text(e.number), {}).get('change_way_1')
                         and 6 in self.rows('interactPointStuff').get(e.serial, {}).get('ai_mode', ())
                         and math.dist(e.xyz, p.raw.xyz) < .5), None)
            chest = next((e for e in p.entries.values() if e.kind == 'InteractComEntity'
                          and e.serial not in self.chests
                          and self.tw.get('components', text(e.number)).get('collect')
                          and math.dist(e.xyz, p.raw.xyz) <= 25), None)
            # A visible warning which creates a disabling effect can be
            # dispelled before it matures. The actual skill owns the purge.
            warning = any(any(self.tw.get('buffs', f'{child}_1').get('control')
                              for _, child in self.tw.get('buffs', f"{fx['No']}_{fx['level']}").get(
                                  'create_new_buffs', ()))
                          for fx in p.props.get('buffs_data', {}).get('oc_buffs', {}).values())
            if len(self.party) > 1 and (threats or enemies):
                await self.battle.fight(self, threats or enemies)
            elif len(self.party) > 1 and self.battle.spread:
                # A quota can advance the objective while a surviving
                # monster is withdrawn. Walk back to the leader before
                # accepting the next shared navigation frame.
                await self.battle.regroup()
            elif self.controlled() or warning and self.clock.elapsed >= self.cd.get(CLEANSE, 0):
                if (self.clock.elapsed >= self.cd.get(CLEANSE, 0)
                        and p.props['attr']['MP'] >= self.tw.get('skill_dmg', f'{CLEANSE}_{level_cap.HARD_CAP}')['MP']):
                    await self.cast(CLEANSE, [p.raw.entity.id])
                await self.step(.25)
            elif threats or enemies:
                await self.fight(threats or enemies)
            elif p.prompts:
                await self.press(next(iter(p.prompts)))
            elif fire:
                await self.light(fire)
            elif chest:
                await self.collect(chest)
            elif op == 'try_interact_npc':
                if len(self.party) > 1:
                    await self.visit_rooms(data)
                else:
                    await self.dialogue(data)
            elif op == 'start_navigate' and (gate := self.optional_gate()):
                await self.walk(gate)
            elif op == 'start_navigate' and math.dist(p.raw.xyz, data['pos']) > .01:
                self.note('navigate', [round(x, 1) for x in data['pos']])
                await self.navigate(data['pos'])
            else:
                await self.step(.5)
        self.note('clear', len(p.kills), p.stages, self.flights, self.buttons, self.opens)


class Playable(DungeonPlayer):
    """Three independently logged-in characters, one shared instance."""

    async def start(self):
        # step() services every movement frame and combat cue itself. Let
        # the background watcher coalesce team-stat broadcasts between ticks.
        self.config = replace(self.config, tick_seconds=1.)
        await super().start()

    async def teammate(self, index, school, name):
        client = await self.client().__aenter__()
        await client.login(self.config.users[index])
        spec = self.tw.get('school_show', school)
        with patch.dict(CHARACTER, school=school, body_type=spec['bodytype'][0]):
            pid = await client.create(name)
        await client.enter(pid)
        role = DungeonPlayer()
        role.config, role.root, role.server = self.config, self.root, self.server
        role.tw, role.world, role.clock = self.tw, self.world, self.clock
        role.scene, role.space_id = self.scene, None
        role.trace, role.debug_battle = self.trace, self.debug_battle
        role.model_id = spec['model_id_2'][0]
        role.model = self.tw.get('model', role.model_id)
        role.danger, role.run_speed = self.danger, self.run_speed
        role.peer = Voter(client)
        self.addAsyncCleanup(role.peer.close)
        role.peer.now = lambda: self.clock.elapsed
        role.viewer = self.world.players[client.entity.guid]
        await self.world.change(client.entity.guid, 'dungeon_role',
                                lambda state: prepare_character(state, self.world, school=school))
        await role.peer.wait_for(lambda: role.peer.props['base']['level'] == level_cap.HARD_CAP,
                                 desc='party loadout')
        role.reset_controls()
        role.step = self.step
        return role

    async def play(self, scene):
        self.scene = scene
        self.party = (self, await self.teammate(1, HUASHAN, '霜天少侠'),
                      await self.teammate(2, WUDANG, '太和少侠'))
        self.battle = PartyBattle(self)
        for role in self.party:
            role.healer = self if role is not self else None
        await self.enter(scene)
        for role in self.party:
            role.space_id = self.space_id
        await self.drive(scene)
        await self.finish()

    async def visit_rooms(self, params):
        # subspace_options[1] and instance_service:166–196. Each occupant
        # must clear their own five guards before the parent gate opens.
        targets = []
        for role in self.party:
            await role.dialogue(params)
            self.assertIn(role.peer.raw.map_no, self.tw.get('scene_info', self.scene)['child_ins_no'])
            guards = {e.wire for e in role.peer.entries.values() if e.kind == 'Monster'}
            self.assertEqual(len(guards), sum(bool(r['is_loaded']) for r in role.rows('monster').values()))
            targets.append(guards)
        self.assertEqual(len({r.peer.raw.map_no for r in self.party}), len(self.party))
        self.note('rooms', [r.peer.raw.map_no for r in self.party])
        for role, guards in zip(self.party, targets):
            start = self.clock.elapsed
            while alive := role.peer.living(guards):
                self.assertLess(self.clock.elapsed - start, 120, role.where())
                await self.battle.fight(role, alive)
            self.assertLessEqual(guards, role.peer.kills & role.peer.hits.keys())
        for role in self.party:
            gate, = (e for e in role.peer.entries.values() if e.kind in ('Npc', 'BattleNpc')
                     and self.tw.get('npcs', e.number).get('button_1_function') == 201)
            for chest in list(role.peer.entries.values()):
                if chest.kind == 'InteractComEntity' and self.tw.get('components', text(chest.number)).get('collect'):
                    self.assertTrue(await role.walk(chest.xyz))
                    await role.collect(chest)
            self.assertTrue(await role.walk(gate.xyz))
            await role.dialogue(dict(npc_sid=gate.serial))
            self.assertEqual((role.peer.raw.map_no, role.peer.raw.space_id), (self.scene, self.space_id))


def _case(scene):
    async def play_scene(self):
        self.started = time.perf_counter()
        try:
            await self.play(scene)
        except Exception as exc:
            if self.trace:
                self.note('failed', self.where(), self.peer.props.get('buffs_data', {}).get('oc_buffs', {}).keys(),
                          self.last_rejections(), repr(exc)[:400])
            raise
    return play_scene


for _scene in SCENES:
    setattr(Playable, f'test_{_scene}', _case(_scene))
