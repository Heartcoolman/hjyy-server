"""P3-A dungeon boss mechanics against the real TW tables (server-only draft)."""
import asyncio
from collections import deque
from contextlib import contextmanager
from copy import deepcopy
import math
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from hjyy.entities.base import Entity
from hjyy.protocol.entity_id import IdCodec, new_id
from hjyy.services import battle_hits, boss_ai, dungeon, dungeon_cues, equipment, growth
from hjyy.services.airborne import Airborne
from hjyy.services.battle_hits import monster_strike
from hjyy.services.battle_math import Hit
from hjyy.services.combat import Cast, Combat
from hjyy.services.dungeon import DungeonInstance, DungeonManager, dungeon_point
from hjyy.services.tw_data import TwData
from hjyy.services.tw_contracts import sync_event

# boss_no -> the dungeon whose fuben_rewards row lists it.
BOSSES = {18017: 2040, 22007: 2040, 18200: 2041, 18201: 2041,
          18027: 2050, 18016: 2050, 18028: 2050}
HP = 10 ** 8


def setUpModule():
    global TW
    TW = TwData.load()


class _Props:
    def __init__(self, state):
        self._state = state

    def snapshot_root(self, name, view):
        return deepcopy(self._state[name])

    def has_root(self, name):
        return name in self._state


class _World:
    def __init__(self):
        self.tw, self.players = TW, {}
        self.app = SimpleNamespace(db=SimpleNamespace(delivered=self._none), codec=IdCodec())
        self.dungeons = DungeonManager(self)

    async def _none(self, *args):
        return None

    async def change_locked(self, player, operation, change):
        draft = deepcopy(player.state)
        change(draft)
        player.state.clear()
        player.state.update(draft)

    async def flush_owner(self, player):
        if not player.lock.locked():
            raise RuntimeError('Character lock required')


def _player(world, guid, spaceno, position):
    school = 3
    state = {'base': dict(school=school, level=60, exp=TW.level_start(60)),
             'attr': dict(HP=HP, HP_MAX=HP), 'tasks_data': {}, 'tasks_finish_map': {}}
    equipment.initialize(state, TW)
    growth.initialize(state, TW)
    state['attr'].update(HP=HP, HP_MAX=HP)
    entity = Entity('Avatar', guid.to_bytes(12, 'little'), guid)
    body = SimpleNamespace(school=school, level=60, spaceno=spaceno, yaw=0.0,
                           body_type=TW.get('school_show', school)['bodytype'][0],
                           position=tuple(position))
    synced, replies, sent, logs = [], [], [], []

    async def reply(name, *args):
        replies.append((name, args))

    async def send(method, payload):
        sent.append(payload)

    session = SimpleNamespace(
        app=SimpleNamespace(world=world, codec=world.app.codec), entity=entity, state='IN_GAME', reply=reply,
        conn=SimpleNamespace(send=send, abort=lambda: None),
        log=lambda *a, **k: logs.append(k))
    actor = SimpleNamespace(
        entity=entity, guid=guid, body=body, properties=_Props(state),
        sync=lambda event, data, **kw: synced.append((event, data)),
        activity=SimpleNamespace(finish=lambda **kw: None), stop_run=lambda *a, **kw: None)
    player = SimpleNamespace(
        guid=guid, state=state, actor=actor, session=session, pending=False,
        view=SimpleNamespace(members={}, private_monsters={}, epoch=1),
        air=Airborne(), travel=None,
        lock=asyncio.Lock(), combat=Combat(), synced=synced, replies=replies,
        sent=sent, logs=logs)
    world.players[guid] = player
    return player


class _Arena:
    """One real boss actor in a real DungeonInstance, facing +Z at its spawn."""

    def __init__(self, boss_no, *offsets, number=None, scene=None):
        self.world = _World()
        self.spaceno = spaceno = scene or BOSSES[boss_no]
        number = number or boss_no
        table = TW.rows[f'spaces.s{spaceno}.monster']
        serial = next(r['serial_id'] for r in table.values() if r['monster_no'] == number)
        app = SimpleNamespace(entity=lambda kind, rid: Entity(kind, rid, 9000))
        self.mob = dungeon_point(TW, spaceno, serial, number, 60).create(app)
        self.body = self.mob.body
        self.body.yaw = 0.0
        self.mob.stream.events = deque(maxlen=10_000)
        now = time.time()
        self.inst = DungeonInstance(
            space_id=new_id(), spaceno=spaceno, team_id=None, owner_key='test',
            created_at=now, expires_at=now + 7200, entrance=self.body.position,
            orientation=0.0, boss_numbers=(boss_no,), boss_rewards_ind=(),
            boss_rewards_team=(), one_time_bonus=0, hard_level=0, reward_limit=1,
            avg_level=60)
        self.inst.monsters[self.mob.guid] = self.mob
        if number == boss_no:
            self.inst.boss_actors[number] = self.mob
        self.world.dungeons.instances[self.inst.space_id] = self.inst
        self.players = [self.join(guid, offset)
                        for guid, offset in enumerate(offsets or ((0, 3),), 1)]
        self.body.target = self.players[0].actor.entity.wire_id
        self.now = now

    def at(self, x, z):
        bx, by, bz = self.body.position
        return (bx + x, by, bz + z)

    def join(self, guid, offset):
        player = _player(self.world, guid, self.spaceno, self.at(*offset))
        player.space_id = self.inst.space_id
        pid = player.session.entity.wire_id
        self.inst.members[pid] = (self.spaceno, player.actor.body.position, 0.0)
        self.inst.member_guids[pid] = guid
        self.inst.members_in_space.add(pid)
        player.view.members[self.mob.guid] = SimpleNamespace(actor=self.mob)
        return player

    async def cast(self, skill_id=None, after=0.0):
        self.now += after
        self.cast_at = self.now
        if skill_id:
            boss_ai.update_stage(self.mob)
            self.body.boss_state.queued = [skill_id]
        holder = self.players[0]
        async with holder.lock:
            await monster_strike(self.world, holder, self.mob, self.now)

    async def tick(self, after=0.0):
        self.now += after
        await boss_ai.tick(self.world, self.inst, self.now)

    async def cue(self, index=0, *, before=0.):
        animation = self.body.boss_state.animation
        self.now = self.cast_at + animation.events[index][0] - before
        await boss_ai.tick(self.world, self.inst, self.now)

    async def run(self, seconds, step=0.1):
        for _ in range(round(seconds / step)):
            await self.tick(step)

    def lost(self, player):
        return HP - player.state['attr']['HP']

    def heal(self):
        for player in self.players:
            player.state['attr']['HP'] = HP

    def casts(self):
        return [e.data[1] for e in self.mob.stream.events
                if e.number == sync_event('ServerSkill')]

    def packets(self):
        return [e.data for e in self.mob.stream.events
                if e.number == sync_event('BehitPacked')]


class TableEvidence(unittest.TestCase):
    def test_seven_shard_projection_matches_every_formal_boss_action_and_variant(self):
        actions, missing = set(), set()
        for scene in dungeon.SUPPORTED_SPACENOS:
            for placement in TW.rows[f'spaces.s{scene}.monster'].values():
                n = placement['monster_no']
                plan = boss_ai._plan(n)
                if not plan:
                    continue
                model = TW.get('monsters_show', n)['model_id']
                for stage, group in enumerate(plan['unlock'], 1):
                    transitions = (v for k, v in plan.get('transition', {}).items() if k == stage)
                    for skill in (*group, *plan['basic'], *transitions):
                        actions.add((skill, model))
                        if dungeon_cues.monster_clip(TW, n, skill, stage=stage) is None:
                            missing.add((skill, model))
                        count = TW.get('skill', f'{skill}_1').get('normal_attack_flag', 0)
                        for variant in range(count):
                            self.assertIn(f'{skill}_{model}_{variant}', dungeon_cues.records())
        self.assertEqual(len(actions), 192)
        self.assertEqual(missing, {(105106, 4077), (190503, 4100), (190504, 4100)})
        self.assertEqual(TW.get('buffs', '30432_1')['add_hit_ids'], ((10510601, 1),))
        self.assertIsNone(dungeon_cues.timeline(190501, 4077))

    def test_yunmeng_animation_key_order_and_field_timings(self):
        for model in TW.get('school_show', 3)['model_id_2']:
            base = TW.get('skill', '301001_1')['skill_id']
            self.assertIsNone(dungeon_cues.timeline(301001, model))
            self.assertEqual([e[2] for e in dungeon_cues.timeline(base, model)['events']], ['30101'])
            self.assertEqual([e[2] for e in dungeon_cues.timeline(321, model)['events']],
                             ['32101', '32102', '32103', '32104'])
            field, heal = dungeon_cues.timeline(324, model)['events']
            self.assertEqual((field[1:], heal[1:]), ((5, '324001'), (104, '32401')))
            self.assertEqual(field[0], heal[0])
            self.assertFalse(dungeon_cues.timeline(327, model)['events'])
        skill = TW.get('skill', '327_1')
        self.assertEqual(skill['magic_ids'], (327001,) * 9)
        self.assertEqual(len(skill['magic_start_times']), 9)

    def test_schedule_covers_the_seven_reward_bosses_with_prototype_skills(self):
        listed = {no for space in (2040, 2041, 2050)
                  for no in TW.get('fuben_rewards', space)['boss_no']}
        bosses = boss_ai.SERVER_DRAFT_FSM_SCHEDULE['bosses']
        self.assertEqual(set(bosses), listed)
        for boss_no, plan in bosses.items():
            proto = TW.get('proto_monsters', TW.get('monsters', boss_no)['prototype_id'])
            skills = [*plan['basic'], *plan.get('transition', {}).values(),
                      *(no for group in plan['unlock'] for no in group)]
            self.assertLessEqual(set(skills), set(proto['posi_skill']), boss_no)
            self.assertEqual(len(plan['unlock']), len(plan['thresholds']) + 1)

    def test_every_field_is_tied_to_its_skill_by_the_table(self):
        for skill_id, numbers in boss_ai.SKILL_MAGIC_FIELDS.items():
            for number in numbers:
                row = TW.get('magic_fields', f'{number}_1')
                if row.get('cs_no') and not row.get('use_skill_num'):
                    for child in row['cs_no']:
                        self.assertEqual(
                            TW.get('magic_fields', f'{child}_1')['use_skill_num'], skill_id)
                else:
                    self.assertEqual(row['use_skill_num'], skill_id)

    def test_engage_reach_uses_the_basic_attack(self):
        arena = _Arena(18016)
        row, point, radius, delay = arena.body.point.attack
        # The first posi_skill, 300601, is a 40 m transition circle.
        self.assertEqual((row['id'], point['skill_id']), (300603, 300603))
        self.assertEqual((radius, delay), (4.0, 2.0))

    def test_boss_area_polygons(self):
        for boss_no, spaceno in BOSSES.items():
            serial = next(r for r in TW.rows[f'spaces.s{spaceno}.monster'].values()
                          if r['monster_no'] == boss_no)
            x, y, z = serial['position']
            self.assertTrue(boss_ai.in_boss_area(TW, spaceno, boss_no, (x, y, z)), boss_no)
            self.assertFalse(boss_ai.in_boss_area(TW, spaceno, boss_no, (x + 500, y, z)))
        self.assertFalse(boss_ai.in_boss_area(TW, 2040, 1, (0, 0, 0)))


class BossFight(unittest.IsolatedAsyncioTestCase):
    async def test_move_out_before_impact_enter_late_or_leave_the_scene(self):
        arena = _Arena(18017, (0, 5), (0, -6), (0, 4), (0, 3), (0, 2))
        dodge, late, high, gone, other = arena.players
        arena.body.hate[dodge.guid] = 1
        await arena.cast(300402)
        await arena.cue(before=.1)
        dodge.actor.body.position = arena.at(0, -2)
        late.actor.body.position = arena.at(0, 2)
        x, y, z = high.actor.body.position
        high.actor.body.position = x, y + 100, z
        gone.view.members.clear()
        other.actor.body.spaceno = 2051  # even a stale parent subscription cannot leak damage
        self.assertFalse(arena.body.advance(arena.world, dodge, arena.mob, arena.now))
        self.assertEqual(arena.body.yaw, 0)
        await arena.cue()
        self.assertGreater(arena.lost(late), 0)
        for player in (dodge, high, gone, other):
            self.assertEqual(arena.lost(player), 0)
        arena.body.attrs['HP'] //= 2
        await arena.world.dungeons._track_boss_and_wipe(arena.inst, set(arena.inst.members))
        self.assertTrue(late.replies)
        self.assertFalse(gone.replies or other.replies)

    async def test_shown_variant_matches_one_real_animation_and_its_repeated_hits(self):
        for boss, skill, model in ((22126, 190501, 4100), (22125, 190401, 4099)):
            arena = _Arena(boss, (0, 3), (0, 3), scene=2126)
            for variant in range(TW.get('skill', f'{skill}_1')['normal_attack_flag']):
                with self.subTest(boss=boss, variant=variant):
                    await arena.cast(skill, after=5)
                    wire = [e.data for e in arena.mob.stream.events if e.number == sync_event('ServerSkill')]
                    self.assertEqual(wire[-1][5], variant)
                    clip = dungeon_cues.timeline(skill, model, variant)
                    for index, (_, _, key) in enumerate(clip['events']):
                        before = len(arena.packets())
                        await arena.cue(index, before=.001)
                        self.assertEqual(len(arena.packets()), before)
                        await arena.cue(index)
                        sid = f'{skill}_1_{key}'
                        count = 1 if TW.get('hit_points', sid).get('attack_range') == 1 else 2
                        self.assertEqual([p[0][1] for p in arena.packets()[before:]], [sid] * count)
            await arena.tick(5)
            self.assertIsNone(arena.body.boss_state.animation)

    async def test_field_only_warning_is_not_an_instant_melee_hit(self):
        for skill, expected in ((190503, 10191), (190504, 10192)):
            arena = _Arena(22126, scene=2126)
            await arena.cast(skill)
            zone, = arena.body.boss_state.active_fields
            self.assertEqual(zone.row['no'], expected)
            self.assertEqual(zone.timers[0], 3.)
            await arena.tick(2.99)
            self.assertFalse(arena.packets())
            await arena.tick(.02)
            self.assertEqual(len(arena.packets()), 1)
            if skill == 190503:
                self.assertEqual(zone.follow, 'target')
                self.assertEqual(zone.timers, (3., 6., 9.))

    async def test_summoned_balls_use_distinct_once_only_explosions(self):
        arena = _Arena(28062, scene=2127)
        arena.inst.flow = SimpleNamespace(room_owners={}, monsters={4: {}}, monster_level=60)
        ids = iter(range(9001, 9004))
        arena.world.app.entity = lambda kind, raw: Entity(kind, raw, next(ids))
        await arena.cast(105005)
        await arena.cue(before=.001)
        self.assertFalse(arena.inst.summons)
        await arena.cue(1)
        holder = arena.players[0]
        adds = [mob for wave in arena.inst.summons.values() for mob in wave]
        self.assertEqual([(m.template, m.body.point.attack[0]['id']) for m in adds],
                         [(28067, 104603), (28068, 104604)])
        for mob in adds:
            holder.view.members[mob.guid] = SimpleNamespace(actor=mob)
            async with holder.lock:
                await monster_strike(arena.world, holder, mob, arena.now)
        await arena.tick(1.18)
        self.assertEqual(arena.lost(holder), 0)
        await arena.tick(.01)
        first = arena.lost(holder)
        self.assertGreater(first, 0)
        self.assertIn(1, holder.combat.effects)
        await arena.tick(.02)
        for mob in adds:
            self.assertTrue(mob.body.retired)
            self.assertIsNone(mob.body.died)
            self.assertFalse(mob.body.advance(arena.world, holder, mob, arena.now + 3))
        await arena.tick(3)
        self.assertEqual(arena.lost(holder), first)

    async def test_private_target_waits_for_prior_commit_then_rechecks_identity(self):
        for leave in (False, True):
            arena = _Arena(18017)
            player = arena.players[0]
            arena.world.dungeons.candidates_for(player)
            target = arena.mob.entity.wire_id
            skill = TW.get('skill', '301_1')
            cast = Cast(skill, TW.get('skill_dmg', '301_1'), 301, 1, player.view.epoch,
                        target, arena.now + 1, yaw=math.pi)
            player.combat.cast = cast
            battle_hits._reserve(arena.body)
            args = [2, [301, 30101, [], 0, [[target]], target], {}]
            with patch.object(battle_hits, 'strike', return_value=None) as strike:
                async with player.lock:
                    cue = asyncio.create_task(battle_hits.report(arena.world, player, args, arena.now))
                    await asyncio.sleep(0)
                    self.assertFalse(cue.done())
                    if leave:
                        player.view.members.clear()
                    battle_hits._release(arena.body)
                    result = await asyncio.wait_for(cue, 1)
                self.assertEqual(result, 'hit_target_not_visible' if leave else None)
                self.assertEqual(strike.await_count, int(not leave))
                self.assertEqual(cast.points, set() if leave else {30101})

    async def test_fan_hits_every_member_inside_it(self):
        # 300402: 45 degree half angle, 14 m.
        arena = _Arena(18017, (0, 5), (4, 9), (0, -6), (0, 20))
        front, side, behind, far = arena.players
        await arena.cast(300402)
        await arena.cue(before=.001)
        self.assertFalse(arena.packets())
        await arena.cue()
        self.assertGreater(arena.lost(front), 0)
        self.assertGreater(arena.lost(side), 0)
        self.assertEqual((arena.lost(behind), arena.lost(far)), (0, 0))
        self.assertEqual(arena.casts(), [300402])
        self.assertEqual(len(arena.packets()), 2)
        message = arena.mob.entity.rpc('rpc_skill_notify', 300402)[1]
        for player in arena.players:
            self.assertEqual(player.sent, [message])
            self.assertFalse(player.lock.locked())

    async def test_basic_attack_has_no_tip_and_keeps_the_interval(self):
        arena = _Arena(18017)
        arena.body.boss_state = boss_ai.BossState(skill_cds={300402: 1e12, 300409: 1e12})
        await arena.cast()
        self.assertEqual(arena.casts(), [300401])
        self.assertEqual(arena.players[0].sent, [])
        clip = dungeon_cues.timeline(300401, 4000)
        self.assertEqual(arena.body.next_attack, arena.now + clip['duration'])
        for index, (_, _, cue) in enumerate(clip['events']):
            await arena.cue(index)
            self.assertEqual(len(arena.packets()), index + 1)
            self.assertEqual(arena.packets()[-1][0][1], f'300401_1_{cue}')

    async def test_busy_ally_is_hit_on_the_next_tick(self):
        arena = _Arena(18017, (0, 5), (1, 5))
        ally = arena.players[1]
        async with ally.lock:
            await arena.cast(300402)
            self.assertEqual(arena.lost(ally), 0)
            await arena.cue()
            self.assertEqual(arena.lost(ally), 0)
        ally.actor.body.position = arena.at(0, -30)  # already hit: too late to leave
        await arena.tick(0.1)
        self.assertGreater(arena.lost(ally), 0)

    async def test_ally_hit_expires_while_acquiring_lock(self):
        for change in ('death', 'reset', 'leave'):
            with self.subTest(change=change):
                arena = _Arena(18017, (0, 5), (1, 5))
                ally = arena.players[1]
                async with ally.lock:
                    await arena.cast(300402)
                    await arena.cue()  # defer the ally's hit
                acquire = ally.lock.acquire

                async def acquire_after_change():
                    if change == 'death':
                        arena.body.died = arena.now
                    elif change == 'reset':
                        boss_ai.reset(arena.body)
                    else:
                        ally.actor.body.spaceno = 2041
                    return await acquire()

                with patch.object(ally.lock, 'acquire', side_effect=acquire_after_change) as lock:
                    await arena.tick(0.1)
                lock.assert_awaited_once()
                self.assertEqual(arena.lost(ally), 0)
                self.assertFalse(arena.body.boss_state.pending_hits)

    async def test_three_rings_land_in_cue_order_and_can_be_left(self):
        # 307205: 7 m, 15 m, 60 m.
        arena = _Arena(18028, (0, 10))
        player = arena.players[0]
        await arena.cast(307205)
        self.assertEqual(arena.packets(), [])
        await arena.cue()
        self.assertEqual(arena.packets(), [])
        await arena.cue(1)
        self.assertEqual([p[0][1] for p in arena.packets()], ['307205_1_30720502'])
        await arena.cue(2)
        self.assertEqual([p[0][1] for p in arena.packets()],
                         ['307205_1_30720502', '307205_1_30720503'])
        self.assertGreater(arena.lost(player), 0)

    async def test_table_vulnerability_and_silence_buffs(self):
        arena = _Arena(22007, (0, 3))
        player = arena.players[0]
        with patch('hjyy.services.battle_hits.calculate',
                   return_value=Hit(100, False, False, False)):
            await arena.cast(300701)
            await arena.cue()
            self.assertEqual(arena.lost(player), 100)
            arena.heal()
            await arena.cast(300710, after=20)
            await arena.cue()
            self.assertIn(10017, player.combat.effects)  # silence for 6 s
            arena.heal()
            await arena.cast(300701, after=1)
            await arena.cue()
            self.assertEqual(arena.lost(player), 175)  # extra_skill_dmg 0.75

    async def test_ground_fire_ticks_burns_and_dies_with_the_boss(self):
        # 10099 sits 13 m ahead of the boss: r=3, every 1 s for 60 s.
        # 15.5 m is past the 14 m cast box but inside the fire.
        arena = _Arena(18016, (0, 20))
        inside = arena.join(2, (0, 15.5))
        arena.players.append(inside)
        await arena.cast(300614)
        self.assertEqual(arena.lost(inside), 0)
        await arena.cue(3, before=.001)
        self.assertEqual(arena.lost(inside), 0)
        await arena.cue(3)
        first = arena.lost(inside)
        self.assertGreater(first, 0)
        self.assertIn(10053, inside.combat.effects)
        await arena.run(3)
        self.assertGreater(arena.lost(inside), first)
        arena.body.died = arena.now
        arena.heal()
        await arena.run(3)
        self.assertEqual(arena.lost(inside), 0)
        self.assertEqual(arena.body.boss_state.active_fields, [])

    async def test_delayed_snow_can_be_dodged(self):
        # 307111 -> creator 10462 -> 10463 under the player, judged at 1.5 s.
        for dodge in (False, True):
            arena = _Arena(18027, (0, 30))
            player = arena.players[0]
            await arena.cast(307111)
            await arena.cue()
            await arena.run(1.3)
            self.assertEqual(arena.lost(player), 0)
            if dodge:
                player.actor.body.position = arena.at(10, 30)
            await arena.run(0.5)
            self.assertEqual(arena.lost(player) > 0, not dodge)

    async def test_parasite_leaves_ground_field_where_the_debuff_ends(self):
        arena = _Arena(18028, (0, 6))
        player = arena.players[0]
        await arena.cast(307203)
        self.assertNotIn(30520, player.combat.effects)
        await arena.cue()
        self.assertNotIn(30520, player.combat.effects)
        self.assertEqual(arena.body.boss_state.active_fields[0].row['no'], 10465)
        await arena.run(.6)
        self.assertIn(30520, player.combat.effects)
        self.assertEqual(arena.lost(player), 0)
        await arena.run(2)
        player.actor.body.position = arena.at(12, 6)
        await arena.run(2.8)
        self.assertEqual(arena.lost(player), 0)
        await arena.run(0.5)
        self.assertGreater(arena.lost(player), 0)
        self.assertEqual(arena.body.boss_state.active_fields[0].center,
                         player.actor.body.position)

    async def test_each_target_gets_one_launcher_and_the_ground_does_not_follow(self):
        arena = _Arena(22121, (0, 12), (25, 0), scene=2126)
        player, other = arena.players
        await arena.cast(190004)
        await arena.cue()
        fields = arena.body.boss_state.active_fields
        self.assertEqual([r.row['no'] for r in fields], [10171, 10171])
        self.assertEqual({r.target for r in fields}, {p.session.entity.wire_id for p in arena.players})
        self.assertEqual(arena.packets(), [])
        await arena.tick(.1)
        self.assertEqual(arena.lost(player), 0)
        player.actor.body.position = arena.at(1, 12)
        await arena.tick(.3)
        self.assertGreater(arena.lost(player), 0)
        self.assertEqual(arena.lost(other), 0)
        patch, = [r for r in fields if r.row['no'] == 10172]
        self.assertEqual(patch.center, player.actor.body.position)
        before = arena.lost(player)
        player.actor.body.position = arena.at(6, 12)
        await arena.tick(1.)
        self.assertGreater(arena.lost(other), 0)
        self.assertEqual(arena.lost(player), before)
        self.assertEqual(patch.center, arena.at(1, 12))
        player.actor.body.position = patch.center
        await arena.tick(.51)
        self.assertGreater(arena.lost(player), before)
        self.assertIn(30066, player.combat.effects)

    async def test_launcher_loses_target_on_exit_and_does_not_hit_someone_else(self):
        arena = _Arena(22123, (0, 10), (0, 11), scene=2126)
        await arena.cast(190204)
        await arena.cue()
        departing, remaining = arena.players
        departing.space_id = new_id()
        await arena.tick(.5)
        zone, = arena.body.boss_state.active_fields
        self.assertEqual((zone.row['no'], zone.target), (10185, remaining.session.entity.wire_id))
        await arena.tick(1.1)
        self.assertEqual(arena.lost(departing), 0)
        self.assertGreater(arena.lost(remaining), 0)

    def test_field_ratio_must_match_both_immutable_rows(self):
        skill = TW.get('skill', '190504_1')
        field = TW.get('magic_fields', '10192_1')
        point = dict(skill_id=skill['id'], field=field, sid=field['id'], damage_pct=3.24)
        self.assertTrue(dungeon.verified_boss_hit(TW, skill, point))
        self.assertFalse(dungeon.verified_boss_hit(TW, skill, dict(point, damage_pct=4)))
        self.assertFalse(dungeon.verified_boss_hit(TW, skill, dict(point, field=dict(field))))
        self.assertFalse(dungeon.verified_boss_hit(TW, dict(skill), point))

    async def test_zero_damage_cues_only_apply_buffs(self):
        arena = _Arena(18027, (0, 100))
        await arena.cast(307110)
        await arena.cue()
        self.assertIn(30516, arena.players[0].combat.effects)
        self.assertEqual((arena.lost(arena.players[0]), arena.packets()), (0, []))
        transition = _Arena(18016)
        await transition.cast(300607)  # only buffs the boss itself
        await transition.cue()
        self.assertIn(10015, transition.body.effects)
        self.assertEqual(transition.lost(transition.players[0]), 0)

    async def test_every_scheduled_skill_resolves(self):
        for boss_no, plan in boss_ai.SERVER_DRAFT_FSM_SCHEDULE['bosses'].items():
            skills = [*plan['basic'], *plan.get('transition', {}).values(),
                      *(no for group in plan['unlock'] for no in group)]
            for skill_id in skills:
                with self.subTest(boss=boss_no, skill=skill_id):
                    arena = _Arena(boss_no, (0, 3), (0, 8))
                    await arena.cast(skill_id)
                    await arena.run(12, 0.2)
                    self.assertEqual(arena.casts(), [skill_id])
                    for player in arena.players:
                        self.assertFalse([log for log in player.logs
                                          if log.get('event') == 'boss_hit_failed'])

    async def test_lethal_boss_hit_uses_the_normal_death_flow(self):
        arena = _Arena(18017)
        player = arena.players[0]
        player.state['attr']['HP'] = 1
        await arena.cast(300402)
        self.assertFalse(player.combat.dead)
        await arena.cue()
        self.assertTrue(player.combat.dead)
        self.assertEqual(player.state['base']['dead_client_info']['killer'], 18017)
        self.assertEqual([e for e, _ in player.synced], [sync_event('Die')])

    async def test_stage_banners_only_for_bosses_with_tip_rows(self):
        for boss_no, stages in ((18017, [2, 3]), (22007, [2]), (18200, []), (18016, [])):
            with self.subTest(boss=boss_no):
                arena = _Arena(boss_no)
                player, manager = arena.players[0], arena.world.dungeons
                for ratio in (1.0, 0.6, 0.6, 0.3, 0.3):
                    arena.body.attrs['HP'] = int(arena.body.attrs['HP_MAX'] * ratio)
                    await manager._track_boss_and_wipe(arena.inst, manager._present_members(arena.inst))
                self.assertEqual(player.replies, [('rpc_boss_stage_changed', (boss_no, False, n))
                                                  for n in stages])
                self.assertGreater(arena.body.boss_state.stage, 1)
        # The 2 -> 3 transition circle is cast before any phase-three mechanic.
        self.assertEqual(boss_ai.choose_skill(TW, arena.mob, arena.now), 300607)

    async def test_mechanics_rotate_on_draft_cooldowns_and_unlock_by_stage(self):
        arena = _Arena(18017)
        boss_ai.update_stage(arena.mob)
        choose = lambda at: boss_ai.choose_skill(TW, arena.mob, at)
        self.assertEqual([choose(0), choose(2), choose(4), choose(6)],
                         [300402, 300409, 300401, 300401])
        self.assertEqual(choose(12), 300402)
        arena.body.attrs['HP'] = arena.body.attrs['HP_MAX'] // 2
        boss_ai.update_stage(arena.mob)
        self.assertEqual([choose(13), choose(13), choose(13)], [300403, 300407, 300408])
        self.assertNotIn(300404, [choose(13) for _ in range(5)])

    async def test_wipe_and_leash_return_restart_from_stage_one(self):
        for how in ('wipe', 'leash'):
            with self.subTest(how):
                arena = _Arena(18016, (0, 13))
                arena.body.attrs['HP'] //= 4
                await arena.cast(300614)
                await arena.cue(3)
                state = arena.body.boss_state
                self.assertEqual(state.stage, 3)
                self.assertTrue(state.active_fields)
                if how == 'wipe':
                    await arena.world.dungeons._reset_wipe(arena.inst)
                else:
                    arena.body.returning, arena.body.hate, arena.body.target = True, {}, b''
                    arena.body.advance(arena.world, arena.players[0], arena.mob, arena.now + 1)
                self.assertEqual((state.stage, state.announced, state.skill_cds,
                                  state.active_fields, state.pending_hits),
                                 (1, 1, {}, [], []))

    async def test_trash_monster_keeps_the_single_prototype_attack(self):
        table = TW.rows['spaces.s2040.monster']
        number = next(r['monster_no'] for r in table.values()
                      if r['monster_no'] not in BOSSES
                      and dungeon_point(TW, 2040, r['serial_id'], r['monster_no'], 60).attack)
        arena = _Arena(18017, (0, 1), number=number)
        await arena.cast()
        self.assertEqual(arena.casts(), [arena.body.point.attack[0]['id']])
        self.assertIsNone(arena.body.boss_state)
        self.assertEqual(len(arena.packets()), 1)


if __name__ == '__main__':
    unittest.main()
