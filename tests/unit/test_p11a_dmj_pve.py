"""TW 63.1.1.79 server-only draft. Real Registry, locked rows, Properties and SQLite.

The timer is injected and transport/visibility are local stand-ins. The tests lower
real monster HP through trusted server hooks, never a client post of a result.
"""
import asyncio
from dataclasses import replace
from datetime import datetime
from functools import cached_property
import json
import random
import sqlite3
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from hjyy.entities.avatar_members import imp_p11_dmj_pve as routes
from hjyy.protocol import prop_codec
from hjyy.protocol.entity_id import new_id
from hjyy.services import battle_hits, combat, day_play, p11_dmj as dmj, p11_guild_bandit_pve as pve
from hjyy.services.airborne import Airborne
from hjyy.services.catalog_world import catalog_world
from hjyy.services.chapter_rules import SHIP
from hjyy.services.movement import Limits, Travel
from hjyy.services.scene_catalog import SceneCatalog
from hjyy.services.teams import Group
from hjyy.storage import guild as store
from hjyy.sync import daily, guild, p7_pve, p11_dmj_pve as sync, tw_permissions
from hjyy.sync.schema import View
from tests.unit import test_piaomiaolu_p4d as harness


def schema():
    base = harness.SCHEMA.children
    team, guild_rule = base['team'], base['guild']
    task = team.children['task_data']
    return replace(harness.SCHEMA, children={
        **base, **sync.ROOTS,
        'guild': replace(guild_rule, children={**guild_rule.children, **sync.GUILD_CHILDREN}),
        'team': replace(team, children={**team.children, 'task_data': replace(
            task, children={**task.children, **sync.TEAM_TASK_CHILDREN})}),
    })


def at(day=2, hour=12, minute=0):
    return int(datetime(2026, 3, day, hour, minute, tzinfo=day_play.TZ).timestamp())


def setUpModule():
    global TW, SCHEMA, REGISTRY
    harness.setUpModule()
    TW, SCHEMA = harness.TW, schema()
    REGISTRY = harness.Registry(harness.load_rpc_names(harness.rpc_tool.INSTALLED),
                                catalog=harness.RpcCatalog.load(harness.rpc_tool.EXPORT)).current


class Contract(unittest.TestCase):
    def test_permission_projection_matches_tw_avatar_contract(self):
        with patch.dict(tw_permissions._GROUPS, sync.PERMISSIONS_GROUPS):
            tw_permissions.verify_catalog(SCHEMA, TW)
        for name in sync.ROOTS:
            self.assertFalse(SCHEMA.children[name].allows(View.OBSERVER))

    def test_routes_and_persistent_fields(self):
        self.assertEqual(len(routes.ROUTES), 22)
        names = harness.load_rpc_names(harness.rpc_tool.INSTALLED)
        for name, spec in routes.ROUTES.items():
            index = harness.rpc_index.calculate_rpc_index(name)
            self.assertEqual(names[index], name)
            self.assertEqual(REGISTRY.by_index[index], name)
            method = REGISTRY.by_name[name]
            self.assertEqual(method.handler.__module__, routes.__name__)
            self.assertEqual(method.requires, 'catalog')
            self.assertEqual(method.signatures, spec.signatures)
        for name in ('bandit_boss_get_current_state', 'bandit_boss_get_boss_info',
                     'bandit_boss_get_damage_info'):
            self.assertTrue(REGISTRY.by_name[name].handler.__module__.endswith('.imp_world_pve'))
        self.assertNotIn('bandit_boss_do_event', REGISTRY.by_name)
        state = sync.restore({sync.SOLO: {'duanwei': 3}})
        self.assertEqual(sync.restore(state)[sync.SOLO]['duanwei'], 3)
        self.assertEqual(TW.get('dmj_singel_param', 1)['reward_time'],
                         TW.get('dmj_single_param', 1)['reward_time'])

    def test_guest_references_match_locked_spawn_and_16_real_mail_templates(self):
        # TW 63.1.1.79: HD/bin_table/index34#74 and index214#0 are now locked.
        (serial, point), = TW.rows['spaces.s1070.monster'].items()
        self.assertEqual(pve.guest_point(TW), (serial, point['position'], point['orientation']))
        self.assertEqual(point['monster_no'], TW.get('guild_guest_fuben', 1)['boss_id'])
        ids = {m for row in TW.rows['guild_guest_fuben_reward'].values() for m in row['dps_reward']}
        self.assertEqual(ids, set(range(4270, 4286)))
        for number in ids:
            template = pve.guest_template(TW, number)
            self.assertEqual(template, TW.get('npc_emails', number))
            self.assertEqual(template['reward_no_list'], (230116 + number - 4270,))
            for reward in template['reward_no_list']:
                self.assertTrue(TW.get('rewards', reward)['fixed_stuff'])


class Case(harness.Case):
    @cached_property
    def limits(self):
        tables = catalog_world(SceneCatalog(self.world.tw), SHIP)
        return Limits.from_row(tables.get('movement', SHIP))

    async def asyncSetUp(self):
        await super().asyncSetUp()
        await self.db.chat(lambda db: db.executescript(pve.SCHEMA))
        world = self.world
        world.app.world = world
        world.now = at()
        world.teams = SimpleNamespace(by_member={})
        world.monsters = {}
        transfer = world.visits.dungeon_transfer

        async def enter(player, scene, sid, *args):
            await transfer(player, scene, sid, *args)
            player.space_id = world.app.codec.parse(sid)

        world.visits.dungeon_transfer = enter
        world.visits.is_dungeon = lambda scene: world.p11_pve.supported(scene)
        self.new_manager()

    def new_manager(self):
        self.world.p11_pve = self.manager = dmj.Instances(
            self.world, auto=False, clock=lambda: self.world.now, rng=random.Random(17))
        self.addAsyncCleanup(self.manager.shutdown)

    async def login(self, char, *, guid):
        original = harness.sync.initialize

        def restore(data, tw):
            original(data, tw)
            daily.initialize(data, tw)
            guild.initialize(data, tw)
            p7_pve.initialize(data, tw)
            sync.restore(data)

        with patch.object(harness, 'SCHEMA', SCHEMA), patch.object(harness.sync, 'initialize', restore):
            player = await super().login(char, guid=guid)
        player.actor.body.school = dmj.owner(player, 'base')['school']
        player.combat = combat.Combat()
        player.view = SimpleNamespace(members={}, private_monsters={}, epoch=1)
        player.session.missing_maps = set()
        player.air = Airborne()
        player.travel = Travel.start(self.limits, self.world.now)
        player.mail_login_task = None
        return player

    async def call(self, player, name, *args):
        method = REGISTRY.by_name[name]
        method.match_keywords(len(args), {})
        start = len(player.sent)
        await method.handler(player.session, name, args)
        return [item for item in player.sent[start:] if item[0] != 'flush']

    async def rows(self, sql, *args):
        return await self.db.chat(lambda db: [tuple(row) for row in db.execute(sql, args)])

    async def solo(self, level=109):
        player = await self.character(level)
        await self.call(player, 'trial_single_decide_duanwei')
        await self.call(player, 'rpc_trial_single_enter_space', 1)
        player.pending = False
        return player

    async def team(self, n=5, level=109, size=5):
        players = [await self.character(level, i + 1) for i in range(n)]
        pids = [dmj._pid(p) for p in players]
        team = Group(new_id(), pids[0], pids + [b''] * (size - n), {})
        self.world.teams.by_member = dict.fromkeys(pids, team)
        return players

    async def reopen(self, players, *, advance=0):
        # A new SQLite connection, fresh entity ids and no live party emulate a
        # process restart. Do not run shutdown to flush uncommitted encounter state.
        self.world.players.clear()
        self.world.teams.by_member.clear()
        self.manager.runs.clear()
        self.manager.by_pid.clear()
        path = self.db.path
        await self.db.close()
        self.db.db = None  # registered cleanup may close the old worker once more
        self.world.app.db = self.db = harness.Database(path)
        await self.db.open()
        await self.db.enable_properties()
        self.addAsyncCleanup(self.db.close)
        self.world.now += advance
        self.new_manager()
        await self.manager.start()
        await self.manager.tick()
        restored = []
        for old in players:
            p = await self.login(old.session.char, guid=old.actor.guid + 20)
            await self.manager.on_relogin(p)
            p.pending = False
            restored.append(p)
        await self.manager.tick()
        return restored

    async def agree(self, player):
        vote = self.manager.pending[dmj._pid(player)]
        self.assertTrue(await self.manager.intercept(player.session, 'rpc_fuben_vote_result',
                                                     (vote.vote_id, b'a')))

    def kill(self, run):
        actor = next(a for a in run.monsters.values()
                     if a.template in run.bosses and a.body.died is None)
        self.assertGreater(actor.body.attrs['HP'], 0)
        actor.body.attrs['HP'] = 0
        actor.body.died = self.world.now
        self.manager.notify_monster_dead(run, actor)
        self.manager.notify_monster_dead(run, actor)
        return actor


class Configuration(Case):
    async def test_all_private_maps_and_schools_resolve_boss_and_timed_waves(self):
        self.assertNotIn(9011, TW.rows['trial_space'])
        self.assertFalse(self.manager.supported(9011))
        for mode, source, placements in ((dmj.TEAM, 'trial_level', 'trial_space'),
                                         (dmj.SOLO, 'dmj_single_level', 'dmj_single_space')):
            rows = TW.rows[source].values()
            maps = {scene for row in rows for scene in row['random_scenes']}
            self.assertEqual(maps, TW.rows[placements].keys())
            for scene in sorted(maps):
                self.assertTrue(self.manager.supported(scene))
                row = next(r for r in rows if scene in r['random_scenes'])
                self.assertEqual(TW.get('scene_info', scene)['level_min'], 109)
                schools = TW.rows['dmj_single_school_wanfa'] if mode == dmj.SOLO else (1,)
                for school in schools:
                    with self.subTest(scene=scene, school=school):
                        run = dmj.Run(mode, row['level'], 1, scene, new_id(), b'', new_id(), {},
                                      at(), at() + row['mijing_finish_time'], (row['random_bosses'][0],), row)
                        dmj._decorate(run, self.world, self.manager.rng, school)
                        self.assertEqual(len({TW.get('trial_env', n)['huchi_group'] for n in run.envs}),
                                         len(run.envs))
                        self.assertTrue(run.minions)
                        for now, serial, no, yaw in run.minions:
                            run.release(self.world, serial, no, yaw, 1, now)
                        self.assertTrue(all(a.body.attrs['HP'] > 0 for a in run.monsters.values()))
                        self.assertTrue(all(a.body.point.scene == scene for a in run.monsters.values()))

    async def test_all_skill_links_and_floor_caps(self):
        for table in ('dmj_single_skillcd_to_skill', 'dmj_single_skillbuff_to_skill'):
            for main, link in TW.rows[table].items():
                no = link['skill']
                school, = TW.get('dmj_single_ps_skill', no)['school']
                skills = {no: {'level': 1}}
                cd, buffs = dmj.skill_effect(TW, 9020, skills, school, main)
                self.assertTrue(cd or buffs)
                self.assertEqual(dmj.skill_effect(TW, 9000, skills, school, main), (0.0, ()))
        self.assertEqual(len(TW.rows['dmj_single_school_wanfa']), 10)
        self.assertEqual(dmj.floor_cap(TW, dmj.TEAM, 0, at()), 190)
        self.assertEqual(dmj.floor_cap(TW, dmj.SOLO, 1, at()), 100)
        self.assertEqual(dmj.floor_row(TW, dmj.SOLO, 1, 2)['level'], 2)


class Solo(Case):
    async def test_server_skill_strike_damages_real_solo_boss(self):
        player = await self.solo()
        run = self.manager.instance_for_player(player)
        target = next(m for m in run.monsters.values() if m.template in run.bosses)
        player.actor.body.position = tuple(target.body.position)
        player.view.members[target.guid] = SimpleNamespace(actor=target)
        cast = combat.Cast(TW.get('skill', '101_1'), TW.get('skill_dmg', '101_1'),
                           101, 101, 1, target.entity.wire_id, self.world.now + 1)
        point = TW.get('hit_points', '101_1_10101')
        before = target.body.attrs['HP']
        self.assertTrue(pve.can_hit(self.world, player, target))
        async with player.lock:
            await battle_hits._strike(self.world, player, [target], cast, point, self.world.now)
        self.assertLess(target.body.attrs['HP'], before)
        self.assertGreater(target.body.attrs['HP'], 0)
        self.assertEqual(target.body.target, dmj._pid(player))
        self.assertEqual(run.phase, dmj.START)

    async def test_entry_and_reject_spoof(self):
        player = await self.solo()
        run = self.manager.instance_for_player(player)
        self.assertIsNotNone(run, player.sent)
        self.assertIn(run.scene, TW.rows['dmj_single_space'])
        self.assertEqual((TW.get('scene_info', run.scene)['level_min'], run.level), (109, 1))
        self.assertEqual((await self.call(player, 'rpc_dmj_single_level'))[-1],
                         ('rpc_trial_single_cur_level_back', ({'level': 1},)))
        self.manager.notify_monster_dead(run, next(iter(run.monsters.values())))
        await self.call(player, 'rpc_trial_single_enter_space', 2)
        await self.call(player, 'rpc_dmj_single_failed')
        self.assertEqual(run.phase, dmj.START)
        self.assertFalse(self.read(player, sync.SOLO)['trial_max_level_data'])
        self.world.now += 10
        self.kill(run)
        await self.manager.tick()
        self.assertEqual(run.phase, dmj.PASS)
        await self.call(player, 'rpc_trial_single_giveup')
        self.assertEqual(run.phase, dmj.GIVEUP)
        await self.call(player, 'rpc_dmj_single_set_resume_reward_num', True)
        self.assertFalse(self.manager.runs)
        root = self.read(player, sync.SOLO)
        self.assertEqual(root['trial_max_level_data'][run.tier], {1: 10})
        self.assertEqual((root['join_week_cnt'], root['reward_week_cnt']), (1, 1))


    async def test_failed_transfer_refunds_and_does_not_award(self):
        player = await self.character(109)
        await self.call(player, 'trial_single_decide_duanwei')
        with patch.object(self.world.visits, 'dungeon_transfer', side_effect=dmj.MoveError('unavailable')):
            await self.call(player, 'rpc_trial_single_enter_space', 1)
        self.assertFalse(self.manager.runs)
        self.assertFalse(self.manager.by_pid)
        self.assertEqual(self.read(player, sync.SOLO)['join_week_cnt'], 0)
        self.assertFalse(await self.rows('SELECT * FROM character_emails'))
        self.assertNotIn(274, self.read(player, daily.DAY_PLAY)['play_times'])

    async def test_disconnected_charge_is_refunded_once_after_sqlite_reopen(self):
        p = await self.character(109)
        await self.call(p, 'trial_single_decide_duanwei')

        async def disconnect(member, *args):
            self.manager.on_player_offline(member)
            del self.world.players[member.actor.guid]
            raise dmj.MoveError('disconnect during transfer')

        with patch.object(self.world.visits, 'dungeon_transfer', disconnect):
            await self.call(p, 'rpc_trial_single_enter_space', 1)
        self.assertEqual(self.read(p, sync.SOLO)['join_week_cnt'], 1)
        self.assertEqual(len(await self.rows("SELECT * FROM p11_pve_shared WHERE kind GLOB 'entry:*'")), 1)
        p, = await self.reopen([p])
        await self.manager.on_relogin(p)
        self.assertEqual(self.read(p, sync.SOLO)['join_week_cnt'], 0)
        self.assertFalse(await self.rows("SELECT * FROM p11_pve_shared WHERE kind GLOB 'entry:*'"))
        self.assertFalse(await self.rows('SELECT * FROM character_emails'))
        await self.call(p, 'rpc_trial_single_enter_space', 1)
        self.assertEqual(self.read(p, sync.SOLO)['join_week_cnt'], 1)
        self.assertFalse(await self.rows("SELECT * FROM p11_pve_shared WHERE kind GLOB 'entry:*'"))

    async def test_solo_lost_after_admission_returns_one_entry_only(self):
        player = await self.solo()
        markers = "SELECT kind FROM p11_pve_shared WHERE kind GLOB 'solo:*'"
        self.assertEqual(len(await self.rows(markers)), 1)
        player, = await self.reopen([player])
        self.assertEqual(self.read(player, sync.SOLO)['join_week_cnt'], 0)
        self.assertFalse(await self.rows(markers))
        await self.manager.on_relogin(player)
        await self.call(player, 'rpc_trial_single_enter_space', 1)
        player.pending = False
        run = self.manager.instance_for_player(player)
        self.world.now = run.deadline
        await self.manager.tick()
        self.assertEqual(run.phase, dmj.FAIL)
        self.assertFalse(await self.rows(markers))
        player, = await self.reopen([player])
        self.assertEqual(self.read(player, sync.SOLO)['join_week_cnt'], 1)
        self.assertFalse(await self.rows('SELECT * FROM character_emails'))

    async def test_refund_marker_and_counter_survive_interrupted_refund_together(self):
        p = await self.character(109)
        await self.call(p, 'trial_single_decide_duanwei')
        release = dmj._release_holds

        def interrupt(db, keys):
            release(db, keys)
            raise sqlite3.OperationalError('interrupt refund')

        with patch.object(self.world.visits, 'dungeon_transfer', side_effect=dmj.MoveError('failed transfer')), \
                patch.object(dmj, '_release_holds', interrupt):
            with self.assertRaisesRegex(sqlite3.OperationalError, 'interrupt refund'):
                await self.call(p, 'rpc_trial_single_enter_space', 1)
        self.assertEqual(self.read(p, sync.SOLO)['join_week_cnt'], 1)
        self.assertEqual(len(await self.rows("SELECT * FROM p11_pve_shared WHERE kind GLOB 'entry:*'")), 1)
        await self.manager.tick()
        await self.manager.tick()
        self.assertFalse(self.manager.by_pid)
        self.assertEqual(self.read(p, sync.SOLO)['join_week_cnt'], 0)
        self.assertFalse(await self.rows("SELECT * FROM p11_pve_shared WHERE kind GLOB 'entry:*'"))
        self.assertFalse(await self.rows('SELECT * FROM character_emails'))

    async def test_low_level_team_clock_and_invalid_floor(self):
        player = await self.solo(108)
        self.assertFalse(self.manager.runs)
        self.assertEqual(self.read(player, sync.SOLO)['duanwei'], 0)
        other = await self.character(109, 2)
        await self.call(other, 'trial_single_decide_duanwei')
        for value in (2, 0, True, '1', 9999):
            await self.call(other, 'rpc_trial_single_enter_space', value)
        self.world.now = at(9, 4, 30)
        await self.call(other, 'rpc_trial_single_enter_space', 1)
        self.assertFalse(self.manager.runs)
        self.world.now = at(9, 5, 30)
        await self.call(other, 'rpc_trial_single_enter_space', 1)
        self.assertTrue(other.pending)
        other.pending = False
        run = self.manager.instance_for_player(other)
        self.world.now = run.deadline + 1
        self.kill(run)
        await self.manager.tick()
        self.assertFalse(self.manager.runs)
        self.assertEqual((run.phase, self.read(other, sync.SOLO)['reward_week_cnt']), (dmj.FAIL, 0))
        self.assertFalse(await self.rows('SELECT * FROM p11_pve_rank'))

    async def test_rejoin_chain_weekly_settlement_once(self):
        player = await self.solo()
        char = player.session.char
        run = self.manager.instance_for_player(player)
        self.manager.on_player_offline(player)
        self.world.players.pop(player.actor.guid)
        self.world.now += 2
        player = await self.login(char, guid=90)
        await self.manager.on_relogin(player)
        self.assertTrue(player.pending)
        player.pending = False
        self.assertIs(self.manager.instance_for_player(player), run)
        self.assertEqual(self.read(player, sync.SOLO)['join_week_cnt'], 1)
        first = self.kill(run)
        await self.manager.tick()
        await self.call(player, 'rpc_trial_single_enter_space', 2)
        player.pending = False
        second = self.manager.instance_for_player(player)
        self.assertIsNot(run, second)
        self.assertEqual(second.previous, 1)
        self.manager.notify_monster_dead(second, first)
        self.assertEqual(second.phase, dmj.START)
        self.world.now += 7
        self.kill(second)
        await self.manager.tick()
        await self.call(player, 'rpc_trial_single_giveup')
        await self.call(player, 'rpc_dmj_single_set_resume_reward_num', True)
        player.pending = False
        await self.call(player, 'rpc_dmj_single_set_resume_reward_num', True)
        self.assertEqual(self.read(player, sync.SOLO)['reward_week_cnt'], 1)
        self.assertEqual(self.read(player, daily.DAY_PLAY)['play_times'][274], 1)
        ans = await self.call(player, 'trial_single_query_me_rank')
        self.assertEqual(ans[-1][1][0]['data']['rank'], 1)
        self.assertNotIn('_earned_level', dmj.owner(player, sync.SOLO))
        self.assertEqual(self.read(player, sync.SOLO)['_earned_level'], 2)
        self.world.now = at(9, 5)
        await self.manager.tick()
        await self.manager.on_relogin(player)
        weekly = await self.rows('SELECT reward_json FROM character_emails WHERE template_no=2713')
        self.assertEqual(len(weekly), 1)
        self.assertTrue(json.loads(weekly[0][0]))
        root = self.read(player, sync.SOLO)
        self.assertEqual(root['pre_week_max_rank'], [[], [run.tier, 2, 1]])
        self.assertEqual((root['last_week_max_level'], root['join_week_cnt'], root['reward_week_cnt']),
                         (2, 0, 0))
        self.world.now = at(16, 5)
        await self.manager.tick()
        self.assertEqual(len(await self.rows('SELECT * FROM character_emails WHERE template_no=2713')), 1)

    async def test_real_floor_chain_rank_and_tier_promotion(self):
        player = await self.solo()
        run = self.manager.instance_for_player(player)
        initial = run.tier
        goal, _ = TW.get('dmj_single_duanwei', initial)['next_lv_condition_1']
        while True:
            self.world.now += 5
            self.kill(run)
            await self.manager.tick()
            if run.level >= goal:
                break
            maximum = run.level + dmj.step_limit(run.row, run.duration)
            await self.call(player, 'rpc_trial_single_enter_space', maximum + 1)
            self.assertFalse(player.pending)
            await self.call(player, 'rpc_trial_single_enter_space', min(goal, maximum))
            self.assertTrue(player.pending)
            player.pending = False
            run = self.manager.instance_for_player(player)
        await self.call(player, 'rpc_trial_single_giveup')
        await self.call(player, 'rpc_dmj_single_set_resume_reward_num', False)
        player.pending = False
        self.assertEqual(self.read(player, sync.SOLO)['reward_week_cnt'], 0)
        result = await self.call(player, 'trial_single_change_duanwei', True)
        self.assertEqual(result[-1][1][0]['errcode'], 0)
        self.assertEqual(self.read(player, sync.SOLO)['duanwei'], initial + 1)
        self.assertEqual(self.read(player, sync.SOLO)['trial_week_max_level'], 0)
        result = await self.call(player, 'trial_single_change_duanwei', True)
        self.assertNotEqual(result[-1][1][0]['errcode'], 0)
        self.assertEqual(self.read(player, daily.DAY_PLAY)['total_play_times'][274], 1)
        self.world.now = at(9, 5)
        await self.manager.tick()
        self.assertEqual(self.read(player, sync.SOLO)['pre_week_max_rank'], [[], [initial, goal, 1]])

    async def test_reward_limit_across_days_and_timeout_after_pass(self):
        player = await self.solo()
        for i in range(4):
            if i:
                self.world.now = at(2 + i)
                await self.call(player, 'rpc_trial_single_enter_space', 1)
                player.pending = False
            run = self.manager.instance_for_player(player)
            self.world.now += 5
            self.kill(run)
            await self.manager.tick()
            if not i:
                await self.call(player, 'rpc_trial_single_enter_space', 2)
                player.pending = False
                failed = self.manager.instance_for_player(player)
                self.world.now = failed.deadline
                await self.manager.tick()
                self.assertEqual(failed.phase, dmj.PARTIAL)
            else:
                await self.call(player, 'rpc_trial_single_giveup')
                await self.call(player, 'rpc_dmj_single_set_resume_reward_num', True)
            player.pending = False
        self.assertEqual(len(await self.rows('SELECT * FROM character_emails')), 3)
        self.assertEqual(self.read(player, sync.SOLO)['reward_week_cnt'], 3)
        self.assertEqual(self.read(player, daily.DAY_PLAY)['total_play_times'][274], 4)

    async def test_trained_effect_only_lives_inside_instance(self):
        player = await self.character(109)
        await self.call(player, 'trial_single_decide_duanwei')
        await self.edit(player, lambda data: dmj.reward(TW, data, [91384]))
        await self.call(player, 'rpc_dmj_skill_level_up', 1)
        no = TW.get('dmj_single_ps_skill', 1)['buff_id']
        await self.call(player, 'rpc_trial_single_enter_space', 1)
        player.pending = False
        self.assertIn(no, player.combat.effects)
        self.assertIn(str(no), dmj.owner(player, 'buffs_data')['oc_buffs'])
        await self.call(player, 'rpc_trial_single_giveup')
        self.assertNotIn(no, player.combat.effects)
        self.assertNotIn(str(no), dmj.owner(player, 'buffs_data')['oc_buffs'])
        self.assertEqual(self.read(player, sync.SKILLS)[1]['level'], 1)

    async def test_training_refund_costs_and_cast_scope(self):
        player = await self.character(109)
        await self.call(player, 'trial_single_decide_duanwei')
        deny = await self.call(player, 'rpc_dmj_skill_level_up', 7)
        self.assertEqual(deny[-1][1][0]['errcode'], 104341)
        await self.edit(player, lambda data: dmj.reward(TW, data, [91384]))
        award = TW.get('rewards', 91384)['gamescore'][0][1]
        for skill in (None, True, 10):
            deny = await self.call(player, 'rpc_dmj_skill_level_up', skill)
            self.assertNotEqual(deny[-1][1][0]['errcode'], 0)
        for level in (1, 2):
            ok = await self.call(player, 'rpc_dmj_skill_level_up', 7)
            self.assertEqual(ok[-1][1][0]['errcode'], 0)
            self.assertEqual(self.read(player, sync.SKILLS)[7]['level'], level)
        skills = self.read(player, sync.SKILLS)
        train = TW.get('dmj_single_ps_train', (7, 2))
        self.assertEqual(dmj.skill_effect(TW, 9020, skills, 1, 132), (train['reduce_skill_cd'], ()))
        for scene, school in ((5, 1), (9000, 1), (9020, 2)):
            self.assertEqual(dmj.skill_effect(TW, scene, skills, school, 132), (0.0, ()))
        self.assertEqual(self.read(player, 'base')['festival_coins'][1126], award - train['accum_cost'][0][1])
        await self.call(player, 'rpc_dmj_skill_reset')
        await self.call(player, 'rpc_dmj_skill_reset')
        self.assertEqual(self.read(player, sync.SKILLS), {'week_reset_times': 1})
        self.assertEqual(self.read(player, 'base')['festival_coins'][1126], award)


class Team(Case):
    async def test_five_votes_affixes_real_boss_and_weekly(self):
        members = await self.team()
        leader = members[0]
        await self.call(leader, 'rpc_trial_select_level', 1)
        self.assertFalse(self.manager.pending)
        await self.call(leader, 'rpc_start_choose_level_by_leader')
        self.assertEqual(len(self.manager.pending), 5)
        await self.call(leader, 'rpc_trial_select_level', 2)
        self.assertFalse(self.manager.pending[dmj._pid(leader)].vote_id)
        await self.call(leader, 'rpc_trial_select_level', 1)
        for p in members[:-1]:
            await self.agree(p)
        await self.agree(leader)
        self.assertFalse(self.manager.runs)
        await self.agree(members[-1])
        run = self.manager.instance_for_player(leader)
        self.assertEqual(len(run.homes), 5)
        self.assertTrue(run.envs)
        for p in members:
            self.assertEqual(dmj.owner(p, sync.TEAM)['envs'], list(run.envs))
            self.assertFalse(dmj.owner(p, 'votes'))
            self.assertEqual(dmj.owner(p, 'team')['task_data']['trial_select_level']['trial_level'], 1)
            p.pending = False
        self.assertEqual(len(self.manager.candidates_for(leader)), len(run.monsters) + 4)
        await self.call(members[-1], 'rpc_trial_giveup')
        self.assertEqual(run.phase, dmj.START)
        self.world.now += 18
        await self.manager.tick()
        self.kill(run)
        await self.manager.tick()
        self.assertEqual(len(run.recorded), 5)
        await self.call(leader, 'rpc_trial_giveup')
        self.assertFalse(self.manager.runs)
        for p in members:
            p.pending = False
            root = self.read(p, sync.TEAM)
            self.assertEqual((root['trial_max_level_data'], root['reward_week_cnt']), ([1, 18], 1))
            self.assertEqual(self.read(p, daily.DAY_PLAY)['play_times'][129], 1)
        self.world.now = at(9, 5)
        await self.manager.tick()
        await self.manager.tick()
        self.assertEqual(len(await self.rows('SELECT * FROM character_emails WHERE template_no=1345')), 5)

    async def test_ticketless_cancel_only_before_confirmations(self):
        leader, member = await self.team(2)
        await self.call(leader, 'rpc_start_choose_level_by_leader')
        await self.call(member, 'rpc_giveup_choose_level')
        self.assertFalse(self.manager.pending)
        await self.call(leader, 'rpc_start_choose_level_by_leader')
        await self.call(leader, 'rpc_trial_select_level', 1)
        vote = self.manager.pending[dmj._pid(member)]
        await self.call(member, 'rpc_giveup_choose_level')
        await self.call(leader, 'rpc_giveup_choose_level')
        self.assertIs(self.manager.pending[dmj._pid(member)], vote)
        await self.manager.intercept(member.session, 'rpc_fuben_vote_result', (vote.vote_id, b'r'))
        self.assertFalse(self.manager.pending)

    async def test_second_transfer_fails_on_next_floor_and_every_member_returns(self):
        players = await self.team()
        leader = players[0]
        await self.call(leader, 'rpc_start_choose_level_by_leader')
        await self.call(leader, 'rpc_trial_select_level', 1)
        for p in players:
            await self.agree(p)
        for p in players:
            p.pending = False
        prior = self.manager.instance_for_player(leader)
        self.kill(prior)
        await self.manager.tick()
        transfer = self.world.visits.dungeon_transfer

        async def interrupt(member, *args):
            if member is players[1]:
                raise dmj.MoveError('second transfer failed')
            await transfer(member, *args)

        with patch.object(self.world.visits, 'dungeon_transfer', interrupt):
            await self.call(leader, 'rpc_trial_select_level', 2)
        leader.pending = False
        await self.manager.tick()
        await self.manager.tick()
        self.assertFalse(self.manager.runs)
        self.assertFalse(self.manager.by_pid)
        for p in players:
            self.assertEqual(p.actor.body.spaceno, prior.homes[dmj._pid(p)][0])
            state = self.read(p, sync.TEAM)
            self.assertEqual((state['join_week_cnt'], state['reward_week_cnt']), (1, 1))
            self.assertEqual(state['trial_max_level_data'][0], 1)
            self.assertEqual(self.read(p, daily.DAY_PLAY)['play_times'], {129: 1})
        self.assertEqual(len(await self.rows('SELECT * FROM character_emails')), len(players))

    async def test_attacker_affix_and_legal_small_party(self):
        leader, = await self.team(1)
        await self.call(leader, 'rpc_start_choose_level_by_leader')
        await self.call(leader, 'rpc_trial_select_level', 1)
        await self.agree(leader)
        leader.pending = False
        run = self.manager.instance_for_player(leader)
        boss = next(m for m in run.monsters.values() if m.template in run.bosses)
        run.envs = (188,)
        effects = {}
        with patch.object(self.manager.rng, 'random', return_value=0.4):
            dmj.on_monster_hit(self.world, leader, boss, effects, self.world.now)
        self.assertIn(TW.get('trial_env', 188)['monster_attack_debuff'][0][0], effects)
        wrong = await self.character(109, 2)
        self.assertFalse(pve.can_hit(self.world, wrong, boss))

    async def test_vote_rejection_timeout_and_roster_change(self):
        members = await self.team()
        leader = members[0]
        for reason in ('rejected', 'expired', 'changed'):
            await self.call(leader, 'rpc_start_choose_level_by_leader')
            await self.call(leader, 'rpc_trial_select_level', 1)
            vote = self.manager.pending[dmj._pid(leader)]
            if reason == 'rejected':
                await self.manager.intercept(leader.session, 'rpc_fuben_vote_result', (vote.vote_id, b'r'))
            elif reason == 'expired':
                self.world.now = vote.deadline
                await self.manager.tick()
            else:
                self.world.teams.by_member[vote.leader].slots.pop()
                for p in members:
                    await self.agree(p)
            self.assertFalse(self.manager.pending)
            self.assertFalse(self.manager.runs)
            self.assertEqual(self.read(leader, sync.TEAM)['join_week_cnt'], 0)


class Guild(Case):
    async def create_guild(self, players, *, level=1, funds=0, score=0):
        pid, gid, now = players[0].session.char.id, new_id(), self.world.now

        def create(db):
            store.insert_guild(db, dict(gid=gid, hostnum=1, seq=1, name='春雨', intro='', gid_force=1,
                                        level=level, founder=pid, leader=pid, created_at=now))
            for i, p in enumerate(players):
                store.add_member(db, gid, p.session.char.id, 100 if i else 1, now)
            store.add_assets(db, gid, funds, 0, score, funds)

        await self.db.chat(store.atomic, create)
        return gid

    async def test_fees_leader_guild_level_and_permanent_exclusion(self):
        leader, member, third = await self.team(3)
        fee = TW.get('guild_fuben_data', 2044)['open_fee']
        gid = await self.create_guild([leader, member, third], funds=fee - 1)

        async def check(player, no, code):
            (method, (result, origin, info)), = await self.call(player, 'rpc_guild_open_fuben', no)
            self.assertEqual((method, origin), ('rpc_guild_open_fuben_back',) * 2)
            self.assertEqual((result, info['__para__']['fuben_no']), (code, no))
            return info['__cc_guild__']['guild_fuben']['fuben_info']

        self.assertFalse(self.manager.supported(2105))
        await check(leader, 2105, 109281)
        await check(member, 2044, pve.guild.NOT_LEADER)
        await check(leader, 2071, 109282)
        await check(leader, 2044, 109283)
        await self.db.chat(store.atomic, store.add_assets, gid, 1, 0, 0, fee)
        self.assertIn(2044, await check(leader, 2044, 0))
        await check(leader, 2044, 109284)
        self.assertEqual((await self.db.chat(store.assets, gid))[0], 0)
        self.assertEqual(len(await self.rows('SELECT * FROM p11_pve_open')), 1)
        await self.call(leader, 'rpc_start_guild_fuben', 2105, b'a')
        self.assertFalse(self.manager.runs)

    async def test_open_requires_enough_eligible_online_guild_members_before_charging(self):
        leader, member, third, _ = await self.team(4)
        scenes = (2044, 2071, 2083)
        funds = sum(TW.get('guild_fuben_data', no)['open_fee'] for no in scenes)
        gid = await self.create_guild([leader], level=3, funds=funds)

        async def refused(scene):
            (method, (code, back, info)), = await self.call(leader, 'rpc_guild_open_fuben', scene)
            self.assertEqual((method, back), ('rpc_guild_open_fuben_back',) * 2)
            self.assertEqual(code, 10408)
            self.assertEqual(info['__para__'], {'fuben_no': scene})
            self.assertFalse(info['__cc_guild__']['guild_fuben']['fuben_info'])
            self.assertEqual((await self.db.chat(store.assets, gid))[0], funds)
            self.assertFalse(await self.rows('SELECT * FROM p11_pve_open'))

        for no in scenes:
            await refused(no)
        for p in (member, third):
            await self.db.chat(store.atomic, store.add_member, gid, p.session.char.id, 100, self.world.now)
        third.session.state = 'OFFLINE'
        await refused(2044)
        third.session.state = 'IN_GAME'
        third.session.missing_maps.add(2071)
        await refused(2071)
        third.pending = True
        await refused(2083)

    async def test_low_level_guild_member_cannot_fill_last_trial_place(self):
        level = TW.get('scene_info', 2083)['level_min']
        players = await self.team(2, level=level)
        players.append(await self.character(level - 1, 3))
        fee = TW.get('guild_fuben_data', 2083)['open_fee']
        gid = await self.create_guild(players, level=3, funds=fee)
        (_, (code, _, _)), = await self.call(players[0], 'rpc_guild_open_fuben', 2083)
        self.assertEqual(code, 10408)
        self.assertEqual((await self.db.chat(store.assets, gid))[0], fee)
        self.assertFalse(await self.rows('SELECT * FROM p11_pve_open'))

    async def test_member_disconnect_while_waiting_for_leader_lock_prevents_debit(self):
        players = await self.team(3)
        leader = players[0]
        fee = TW.get('guild_fuben_data', 2044)['open_fee']
        gid = await self.create_guild(players, funds=fee)
        async with leader.lock:
            request = asyncio.create_task(pve.guild_request(
                self.manager, leader, 'rpc_guild_open_fuben', [2044]))
            await asyncio.sleep(0)
            self.assertTrue(pve.guild.guild_lock(self.world).locked())
            del self.world.players[players[-1].actor.guid]
        await request
        self.assertEqual(leader.sent[-1][1][0], 10408)
        self.assertEqual((await self.db.chat(store.assets, gid))[0], fee)
        self.assertFalse(await self.rows('SELECT * FROM p11_pve_open'))

    async def test_sequential_boss_rewards_and_replay(self):
        players = await self.team(3)
        leader = players[0]
        await self.create_guild(players, funds=TW.get('guild_fuben_data', 2044)['open_fee'])
        await self.call(leader, 'rpc_guild_open_fuben', 2044)
        for repeat in range(2):
            await self.call(leader, 'rpc_start_guild_fuben', 2044, b'a')
            for p in players[1:]:
                await self.agree(p)
            run = self.manager.instance_for_player(leader)
            for p in players:
                p.pending = False
            await self.call(players[1], 'rpc_add_guild_fuben_join_no')
            await self.call(players[1], 'rpc_add_guild_fuben_join_no')
            self.assertEqual(run.bosses, TW.get('fuben_rewards', 2044)['boss_no'])
            self.kill(run)
            await self.manager.tick()
            self.assertEqual(run.phase, dmj.START)
            self.kill(run)
            await self.manager.tick()
            self.assertFalse(self.manager.runs)
            for p in players:
                p.pending = False
            self.assertEqual(len(await self.rows('SELECT * FROM character_emails')), 2)
            self.assertEqual(self.read(leader, 'guild')['guild_fuben_times'][2044]['fuben_times'], 1)
            self.assertEqual(self.read(leader, daily.DAY_PLAY)['play_times'][52], repeat + 1)

    async def test_guild_trial_higher_dungeons_and_shared_weekly_selection(self):
        players = await self.team(3)
        leader = players[0]
        fee = sum(TW.get('guild_fuben_data', n)['open_fee'] for n in (2071, 2083))
        await self.create_guild(players, level=3, funds=fee)
        for scene in (2071, 2083):
            (reply, (code, *_)), = await self.call(leader, 'rpc_guild_open_fuben', scene)
            self.assertEqual((reply, code), ('rpc_guild_open_fuben_back', 0))
            if scene == 2083:
                await self.call(leader, 'rpc_start_guild_fuben', scene, b'a')
                self.assertFalse(self.manager.pending)
                self.world.teams.by_member[dmj._pid(leader)].slots += [b''] * 5
            await self.call(leader, 'rpc_start_guild_fuben', scene, b'a')
            for p in players[1:]:
                await self.agree(p)
            run = self.manager.instance_for_player(leader)
            for p in players:
                p.pending = False
            for boss in TW.get('fuben_rewards', scene)['boss_no']:
                self.assertEqual(self.kill(run).template, boss)
            await self.manager.tick()
            self.assertFalse(self.manager.runs)
            for p in players:
                p.pending = False
        self.assertEqual(self.read(leader, 'guild')['guild_fuben_join_no'], [2071])
        self.assertEqual(len(await self.rows('SELECT * FROM character_emails')), 1)
        self.world.now = at(9, 5)
        await self.manager.tick()
        self.assertEqual(self.read(leader, 'guild')['guild_fuben_join_no'], [])
        self.assertIsNone(await pve.permit(self.world, players, 2083, self.world.now))

    async def test_guild_week_boundary_blocks_further_hits_and_returns_members(self):
        self.world.now = at(9, 4, 59)
        players = await self.team(3)
        leader = players[0]
        await self.create_guild(players, funds=TW.get('guild_fuben_data', 2044)['open_fee'])
        await self.call(leader, 'rpc_guild_open_fuben', 2044)
        await self.call(leader, 'rpc_start_guild_fuben', 2044, b'a')
        vote = self.manager.pending[dmj._pid(leader)]
        await self.call(players[1], 'rpc_giveup_choose_level')
        self.assertIs(self.manager.pending[dmj._pid(leader)], vote)
        for p in players[1:]:
            await self.agree(p)
        for p in players:
            p.pending = False
        run = self.manager.instance_for_player(leader)
        self.kill(run)
        final = next(m for m in run.monsters.values() if m.body.died is None)
        self.assertTrue(pve.can_hit(self.world, leader, final))
        self.world.now = at(9, 5)
        self.assertFalse(pve.can_hit(self.world, leader, final))
        self.kill(run)  # a late callback cannot complete an expired room
        self.assertNotIn(final.template, run.defeated)
        await self.manager.tick()
        self.assertEqual(run.phase, dmj.FAIL)
        self.assertFalse(self.manager.runs)
        self.assertFalse(await self.rows('SELECT * FROM character_emails'))
        for p in players:
            self.assertEqual(p.actor.body.spaceno, run.homes[dmj._pid(p)][0])
            self.assertNotIn(52, self.read(p, daily.DAY_PLAY)['play_times'])
        self.assertFalse(self.read(leader, 'guild')['guild_fuben_join_no'])

    async def test_guild_vote_expires_on_monday_and_disconnected_selection_refunds(self):
        players = await self.team(3)
        leader = players[0]
        await self.create_guild(players, funds=TW.get('guild_fuben_data', 2044)['open_fee'])
        await self.call(leader, 'rpc_guild_open_fuben', 2044)
        await self.call(leader, 'rpc_start_guild_fuben', 2044, b'a')
        transfer = self.world.visits.dungeon_transfer

        async def interrupt(member, *args):
            if member is players[1]:
                self.manager.on_player_offline(leader)
                del self.world.players[leader.actor.guid]
                raise dmj.MoveError('second transfer failed')
            await transfer(member, *args)

        with patch.object(self.world.visits, 'dungeon_transfer', interrupt):
            for p in players[1:]:
                await self.agree(p)
        self.assertEqual(self.read(leader, 'guild')['guild_fuben_join_no'], [2044])
        leader = await self.login(leader.session.char, guid=11)
        await self.manager.on_relogin(leader)
        self.assertFalse(self.read(leader, 'guild')['guild_fuben_join_no'])
        self.assertFalse(self.manager.runs)
        self.assertFalse(await self.rows("SELECT * FROM p11_pve_shared WHERE kind GLOB 'entry:*'"))
        self.world.now = at(9, 5) - 1
        await self.call(leader, 'rpc_start_guild_fuben', 2044, b'a')
        self.assertEqual(self.manager.pending[dmj._pid(leader)].deadline, at(9, 5))
        self.world.now += 1
        await self.manager.tick()
        self.assertFalse(self.manager.pending)
        self.assertFalse(self.manager.runs)

    async def test_guest_final_hit_credits_only_remaining_hp_once_after_death(self):
        player, = await self.team(1, 72, size=10)
        await self.create_guild([player], score=TW.get('guild_guest_fuben_reward', 1)['xiulian_value'])
        self.world.now = at(8, 9)
        await self.manager.intercept(player.session, 'apply_enter_space', (1070, b'', {}))
        player.pending = False
        run = self.manager.instance_for_player(player)
        actor, = run.monsters.values()
        maximum = actor.body.attrs['HP_MAX']
        tally = run.damage[dmj._pid(player)]
        actor.body.attrs['HP'] = 17
        await pve.record_hit(self.world, player, actor, maximum - 17)
        self.assertEqual(tally['hit'], maximum - 17)
        actor.body.attrs['HP'] = 0
        actor.body.died = self.world.now
        self.assertFalse(pve.can_hit(self.world, player, actor))
        await pve.record_hit(self.world, player, actor, 16)
        self.assertEqual(tally['hit'], maximum - 17)
        await pve.record_hit(self.world, player, actor, 70)
        await pve.record_hit(self.world, player, actor, 70)
        self.manager.notify_monster_dead(run, actor)
        self.assertEqual(tally['hit'], maximum)
        self.assertEqual(run.phase, dmj.START)
        self.world.now = run.deadline
        await self.manager.tick()
        self.assertEqual(await self.rows('SELECT hit FROM p11_pve_guest'), [(maximum,)])
        self.assertEqual(self.read(player, daily.DAY_PLAY)['play_times'][589], 1)

    async def test_guest_schedule_real_hp_and_prize(self):
        player, = await self.team(1, 72, size=10)
        thresholds = TW.get('guild_guest_fuben_reward', 1)
        gid = await self.create_guild([player], score=thresholds['xiulian_value'])

        async def enter():
            return await self.manager.intercept(player.session, 'apply_enter_space', (1070, b'', {}))

        self.assertTrue(await enter())
        self.assertFalse(self.manager.runs)
        self.world.now = at(8, 9)
        await enter()
        player.pending = False
        run = self.manager.instance_for_player(player)
        actor, = run.monsters.values()
        self.assertEqual(actor.template, TW.get('guild_guest_fuben', 1)['boss_id'])
        wire = prop_codec.encode(actor.properties.snapshot(View.OBSERVER))
        self.assertEqual(prop_codec.decode(wire)['attr']['HP'], actor.body.attrs['HP'])
        hit = int(thresholds['dps_demand'][0] / TW.get('guild_guest_fuben', 1)['damage_ratio']) + 1
        await pve.record_hit(self.world, player, actor, hit)
        self.assertEqual(run.damage[dmj._pid(player)]['hit'], 0)
        actor.body.attrs['HP'] -= hit
        await pve.record_hit(self.world, player, actor, hit)
        await pve.record_hit(self.world, player, actor, hit)
        pve.record_support(self.world, player, heal=20, bear=50)
        (name, (counts,)), = await self.call(player, 'rpc_guild_guest_fuben_get_damage_info')
        self.assertEqual(name, 'rpc_guild_guest_fuben_get_damage_info_back')
        self.assertEqual(counts, {'hit': hit, 'heal': 20, 'bear': 50})
        self.world.now = run.deadline
        await self.manager.tick()
        self.assertIn(('rpc_guild_guest_fuben_end', ()), player.sent)
        result = await self.call(player, 'rpc_guild_guest_fuben_get_damage_info')
        self.assertEqual(result, [(name, (counts,))])
        self.assertEqual(self.read(player, daily.DAY_PLAY)['play_times'][589], 1)
        data = await pve.guild.viewer_data(self.world, player.session.char.id)
        await self.db.chat(pve.enrich_guild, self.world.app.codec, gid, data, self.world.now)
        self.assertEqual(data['__cc_guild__']['mem'][dmj._pid(player)]['guest_fuben'], counts)
        self.world.now = run.deadline
        await self.manager.tick()
        player.pending = False
        self.assertFalse(await self.rows('SELECT * FROM character_emails'))
        self.world.now = at(8, 19)
        self.world.refuse_commits = True
        with self.assertRaisesRegex(ValueError, 'injected commit failure'):
            await self.manager.on_relogin(player)
        self.assertEqual(await self.rows('SELECT paid FROM p11_pve_guest'), [(0,)])
        self.assertFalse(await self.rows('SELECT * FROM character_emails'))
        self.world.refuse_commits = False
        await self.manager.on_relogin(player)
        await self.manager.on_relogin(player)
        self.assertEqual(await self.rows('SELECT paid FROM p11_pve_guest'), [(1,)])
        template = TW.get('npc_emails', 4270)
        record, = await self.rows('SELECT template_no,sender_npc,title,content,reward_json FROM character_emails')
        self.assertEqual(record[:4], (4270, template['sender_npc'], template['title'],
                                      template['content'].format(int(pve.guest_score(TW, counts)))))
        self.assertEqual(json.loads(record[4]), {'stuffs': [[505765, 1]], 'tokens': [[3, 200000]]})
        self.assertEqual(self.read(player, 'base')['guild_building_score'], 125)


class Jinling(Case):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        # The merger supplies the chapter hook. The hook is idempotent in the
        # integrated tree, so this same test can also run on the isolated branch.
        original = pve.chapter._story_view
        projection = patch.object(pve.chapter, '_story_view',
                                  lambda data, tw: pve.story_view(original(data, tw), tw))
        projection.start()
        self.addCleanup(projection.stop)
        self.world.now = at(3)

    async def login(self, char, *, guid):
        player = await super().login(char, guid=guid)
        original = player.session.conn.send

        async def send(method, payload):
            if method == harness.GATE_CLIENT['update_aoi_props']:
                update = harness.pb.AoiProp.FromString(payload)
                self.assertEqual(update.guid, player.actor.guid)
                for item in update.props:
                    self.assertEqual([part.svalue for part in item.path], [b'space_data'])
                    player.sent.append(('panel', item.name.svalue, item.oper))
                return
            await original(method, payload)

        player.session.conn.send = send
        return player

    async def party(self, n=3, level=78):
        players = await self.team(n, level)
        task = TW.get('tasks', 9999)
        for player in players:
            player.actor.body.spaceno = task['task_npc_world']
            player.actor.body.position = tuple(task['task_npc_pos'])
        return players

    async def request(self, leader, sid=b'', control=None):
        self.assertTrue(await self.manager.intercept(leader.session, 'apply_enter_space',
                                                     (11000, sid, {} if control is None else control)))

    async def enter_party(self, players):
        await self.request(players[0])
        for player in players[1:]:
            await self.agree(player)
        run = self.manager.instance_for_player(players[0])
        self.assertIsNotNone(run)
        for player in players:
            player.pending = False
            self.assertIs(self.manager.instance_for_player(player), run)
            self.assertEqual(self.tasks(player)[run.jinling.task_id],
                             dict(ID=run.jinling.task_id, No=9999, state=pve.chapter.DOING))
        await self.manager.tick()
        return run

    def monster(self, run, serial):
        return next(a for a in run.monsters.values() if a.placement == serial)

    async def hit(self, player, run, serial, amount=None):
        actor = self.monster(run, serial)
        self.assertTrue(pve.can_hit(self.world, player, actor))
        hp = actor.body.attrs['HP']
        amount = hp if amount is None else amount
        hp = pve.limit_health(self.world, player, actor, max(0, hp - amount))
        actor.body.attrs['HP'] = hp
        if not hp:
            actor.body.died = self.world.now
        actor.body.publish(actor)
        await pve.record_hit(self.world, player, actor, amount)
        if not hp:
            self.manager.notify_monster_dead(run, actor)
            self.manager.notify_monster_dead(run, actor)
        return actor

    async def minions(self, player, run):
        points = TW.get('spaces.s11000.event', 6)['monsters_id_detected']
        self.assertEqual(len(points), 9)
        for serial in points[:-1]:
            await self.hit(player, run, serial)
        self.assertEqual(run.jinling.wait, 6)
        self.assertNotIn(999, run.jinling.alive)
        await self.hit(player, run, points[-1])
        self.assertEqual(run.jinling.wait, 100)

    async def finish_fight(self, player, run):
        await self.minions(player, run)
        await self.hit(player, run, 999)
        for serial in run.jinling.caches:
            await self.hit(player, run, serial)
        await self.hit(player, run, 999)
        self.assertEqual(run.phase, dmj.START)
        self.assertEqual(run.jinling.events_due[101], self.world.now + 3)

    async def test_nine_kills_hp_crossing_five_caches_delay_and_atomic_result(self):
        players = await self.party()
        p = players[0]
        run = await self.enter_party(players)
        state = run.jinling
        self.assertEqual((run.scene, run.level, state.quest, state.wait), (11000, 78, 6, 6))
        self.assertIn(('space', 'quest_no', 6), p.sent)
        self.assertIn(('panel', b'fuben_info', 10), p.sent)
        self.assertIn(('panel', b'fuben_times', 10), p.sent)
        self.assertTrue(any(item[:2] == ('space', 'fuben_info') and 11000 in item[2] for item in p.sent))
        self.manager.notify_monster_dead(run, next(iter(run.monsters.values())))
        self.assertFalse(state.killed)
        await self.minions(p, run)
        await self.manager.tick()
        self.assertIn(('space', 'quest_no', 2), p.sent)
        actor = await self.hit(p, run, 999)
        self.assertEqual(actor.body.attrs['HP'], int(actor.body.attrs['HP_MAX'] * .6))
        self.assertEqual(len(set(state.caches)), 5)
        self.assertFalse(pve.can_hit(self.world, p, actor))
        self.assertNotIn(actor.guid, self.manager.candidates_for(p))
        await self.manager.tick()
        self.assertIn(('space', 'quest_no', 3), p.sent)
        for serial in state.caches[:-1]:
            await self.hit(p, run, serial)
        self.assertFalse(pve.can_hit(self.world, p, actor))
        await self.hit(p, run, state.caches[-1])
        self.assertTrue(pve.can_hit(self.world, p, actor))
        await self.manager.tick()
        self.assertIn(('space', 'quest_no', 4), p.sent)
        await self.hit(p, run, 999)
        self.world.now += 2
        await self.manager.tick()
        self.assertEqual(run.phase, dmj.START)
        self.assertIn(('space', 'quest_no', 5), p.sent)
        self.assertFalse(await self.rows('SELECT * FROM p11_pve_completion'))
        self.world.now += 1
        await self.manager.tick()
        await self.manager.tick()
        self.assertEqual(run.phase, dmj.PASS)
        self.assertFalse(self.manager.runs)
        self.assertIn(('space', 'space_events_101', 101), p.sent)
        self.assertIn(('panel', b'fuben_info', 4), p.sent)
        self.assertIn(('space_del', 'quest_no'), p.sent)
        for player in players:
            self.assertNotIn(state.task_id, self.tasks(player))
            self.assertIn(('finish_task_back', (True, 0, {'task_no': 9999}, state.task_id)), player.sent)
            self.assertEqual(self.read(player, daily.DAY_PLAY)['play_times'], {28: 1})
            self.assertEqual(player.actor.body.spaceno, 7)
        self.assertEqual(await self.rows('SELECT play,credited FROM p11_pve_completion'), [(28, 1)] * 3)
        self.assertFalse(await self.rows("SELECT * FROM p11_pve_shared WHERE kind LIKE 'jlpd:%'"))
        self.assertFalse(await self.rows('SELECT * FROM character_emails'))

    async def test_restart_preserves_hp_first_hit_and_random_caches_and_completion_delay(self):
        players = await self.party()
        p = players[0]
        run = await self.enter_party(players)
        await self.minions(p, run)
        old = await self.hit(p, run, 999, 121)
        first, tid = run.jinling.first[999], run.jinling.task_id
        self.assertEqual(set(first), {dmj._pid(member).hex() for member in players})
        players = await self.reopen(players)
        p = players[0]
        current = self.manager.instance_for_player(p)
        self.assertIsNot(current, run)
        self.assertEqual((current.space_id, current.jinling.task_id), (run.space_id, tid))
        self.assertFalse(pve.can_hit(self.world, p, old))
        actor = self.monster(current, 999)
        self.assertEqual(actor.body.attrs['HP'], old.body.attrs['HP'])
        self.assertFalse(await self.call(p, 'aggro_get_boss_first_hit_info', actor.entity.wire_id))
        p.view.members[actor.guid] = SimpleNamespace(actor=actor)
        msg, = await self.call(p, 'aggro_get_boss_first_hit_info', actor.entity.wire_id)
        self.assertEqual(msg[0], 'rpc_combat_get_boss_first_hit_info')
        self.assertEqual(set(msg[1][1]), {dmj._pid(member) for member in players})
        self.assertTrue(msg[1][1][dmj._pid(p)]['is_leader'])
        await self.hit(players[1], current, 999)
        choices = current.jinling.caches
        await self.hit(p, current, choices[0])
        players = await self.reopen(players, advance=1)
        p = players[0]
        restored = self.manager.instance_for_player(p)
        self.assertEqual(restored.jinling.caches, choices)
        self.assertEqual(restored.jinling.first[999], first)
        self.assertNotIn(choices[0], restored.jinling.alive)
        self.assertFalse(pve.can_hit(self.world, p, self.monster(restored, 999)))
        for serial in choices[1:]:
            await self.hit(p, restored, serial)
        await self.hit(p, restored, 999)
        players = await self.reopen(players, advance=4)
        self.assertFalse(self.manager.runs)
        for member in players:
            self.assertNotIn(tid, self.tasks(member))
            self.assertEqual(self.read(member, daily.DAY_PLAY)['play_times'], {28: 1})
        await self.reopen(players)
        self.assertEqual(await self.rows('SELECT play FROM p11_pve_completion'), [(28,)] * 3)

    async def test_registry_enters_and_votes_through_registered_imp_instance(self):
        # This branch may not edit imp_instance. Route the existing dungeon
        # manager calls to the same intercept the merger installs upstream.
        async def enter(session, *args):
            self.assertTrue(await self.manager.intercept(session, 'apply_enter_space', args))

        async def vote(session, *args):
            self.assertTrue(await self.manager.intercept(session, 'rpc_fuben_vote_result', args))

        self.world.dungeons = SimpleNamespace(apply_enter=enter, fuben_vote=vote)
        players = await self.party(n=5)
        await self.call(players[0], 'apply_enter_space', 11000, b'', {})
        invitation = self.manager.pending[dmj._pid(players[0])]
        for p in players[1:]:
            await self.call(p, 'rpc_fuben_vote_result', invitation.vote_id, b'a')
        run = self.manager.instance_for_player(players[0])
        self.assertIsNotNone(run)
        self.assertEqual(len(run.homes), 5)
        self.assertTrue(all(self.manager.instance_for_player(p) is run for p in players))
        self.assertFalse(self.manager.pending)

    async def test_actual_skill_strike_and_confirmed_entrances(self):
        entrances = {}
        scenes = SimpleNamespace(tw=TW)
        pve.add_entrances(self.world.app, scenes, entrances)
        pve.add_entrances(self.world.app, scenes, entrances)
        actors = {a.template: a for a in entrances[7].values()}
        self.assertEqual(len(entrances[7]), 2)
        self.assertEqual(actors[9009].placement, 170)
        self.assertEqual(actors[409013].body.position, TW.get('tasks', 9999)['task_npc_pos'])
        players = await self.party()
        p = players[0]
        run = await self.enter_party(players)
        await self.minions(p, run)
        actor = self.monster(run, 999)
        p.actor.body.position = tuple(actor.body.position)
        p.view.members[actor.guid] = SimpleNamespace(actor=actor)
        cast = combat.Cast(TW.get('skill', '101_1'), TW.get('skill_dmg', '101_1'),
                           101, 101, 1, actor.entity.wire_id, self.world.now + 1)
        point = TW.get('hit_points', '101_1_10101')
        before = actor.body.attrs['HP']
        async with p.lock:
            await battle_hits._strike(self.world, p, [actor], cast, point, self.world.now)
            loss = before - actor.body.attrs['HP']
            self.assertGreater(loss, 0)
            await pve.record_hit(self.world, p, actor, loss)
        self.assertEqual(run.jinling.alive[999], before - loss)
        self.assertIn(999, run.jinling.first)


    async def test_checkpoint_rollback_and_settlement_retry(self):
        players = await self.party()
        p = players[0]
        run = await self.enter_party(players)
        await self.minions(p, run)
        old = self.monster(run, 999)
        hp = old.body.attrs['HP']
        with (patch.object(pve, '_save_jinling', side_effect=ValueError('reject checkpoint')),
              patch.object(self.world.app.gaps, 'error')):
            await self.hit(p, run, 999)
            choices = run.jinling.caches.copy()
            self.assertTrue(choices)
            with self.assertRaisesRegex(ValueError, 'reject checkpoint'):
                await run.jinling.checkpoint
            with self.assertRaisesRegex(ValueError, 'reject checkpoint'):
                await self.manager.tick()
        self.assertTrue(run.jinling.dirty)
        self.assertFalse(pve.can_hit(self.world, p, old))
        self.assertLess(self.monster(run, 999).body.attrs['HP'], hp)
        self.assertIn(999, run.jinling.first)
        await self.manager.tick()
        self.assertFalse(run.jinling.dirty)
        self.assertEqual(run.jinling.caches, choices)
        for serial in run.jinling.caches:
            await self.hit(p, run, serial)
        await self.hit(p, run, 999)
        self.world.now += 3
        self.world.refuse_commits = True
        with self.assertRaisesRegex(ValueError, 'injected commit failure'):
            await self.manager.tick()
        self.assertFalse(await self.rows('SELECT * FROM p11_pve_completion'))
        self.assertIn(run.jinling.task_id, self.tasks(p))
        self.assertNotIn(28, self.read(p, daily.DAY_PLAY)['play_times'])
        self.world.refuse_commits = False
        await self.manager.tick()
        await self.manager.tick()
        self.assertEqual(await self.rows('SELECT play FROM p11_pve_completion'), [(28,)] * 3)
        self.assertFalse(await self.rows('SELECT * FROM character_emails'))

    async def test_schedule_leader_position_reject_vote_recheck_and_spoof(self):
        players = await self.party()
        leader, member, last = players
        self.world.now = at(4)
        await self.request(leader)
        self.assertEqual(leader.sent[-1][1][1], 10427)
        self.world.now = at(6)
        await self.request(member)
        self.assertEqual(member.sent[-1][1][1], dmj.ERR_TEAM)
        await self.request(leader, sid=new_id())
        self.assertEqual(leader.sent[-1][1][1], 800078)
        await self.request(leader, control={'task_no': 9999})
        self.assertEqual(leader.sent[-1][1][1], dmj.ERR_INVALID)
        leader.actor.body.position = TW.get('spaces.s7.npc', 170)['position']
        await self.request(leader)
        self.assertEqual(leader.sent[-1][1][1], dmj.ERR_INVALID)
        leader.actor.body.position = tuple(TW.get('tasks', 9999)['task_npc_pos'])
        await self.request(leader)
        vote = self.manager.pending[dmj._pid(leader)]
        await self.call(member, 'rpc_giveup_choose_level')
        self.assertIs(self.manager.pending[dmj._pid(leader)], vote)
        self.assertFalse(await self.manager.intercept(member.session, 'rpc_fuben_vote_result',
                                                      (new_id(), b'a')))
        await self.manager.intercept(member.session, 'rpc_fuben_vote_result', (vote.vote_id, b'r'))
        self.assertFalse(self.manager.pending)
        await self.request(leader)
        await self.agree(member)
        last.session.missing_maps.add(11000)
        await self.agree(last)
        self.assertEqual(leader.sent[-1][1][1], 108700)
        self.assertFalse(self.manager.runs)
        self.assertFalse(self.manager.pending)
        for player in players:
            self.assertFalse(any(t['No'] == 9999 for t in self.tasks(player).values()))
            self.assertNotIn(28, self.read(player, daily.DAY_PLAY)['play_times'])

    async def test_interrupted_entry_removes_partial_tasks_and_can_reenter(self):
        players = await self.party()
        transfer = self.world.visits.dungeon_transfer

        async def interrupt(member, *args):
            if member is players[1]:
                raise dmj.MoveError('map unavailable')
            await transfer(member, *args)

        with patch.object(self.world.visits, 'dungeon_transfer', interrupt):
            await self.request(players[0])
            await self.agree(players[1])
            await self.agree(players[2])
        for player in players:
            player.pending = False
        await self.manager.tick()
        self.assertFalse(self.manager.runs)
        for player in players:
            player.pending = False
            self.assertFalse(any(t['No'] == 9999 for t in self.tasks(player).values()))
        self.assertFalse(await self.rows("SELECT * FROM p11_pve_shared WHERE kind LIKE 'jlpd:%'"))
        await self.enter_party(players)
        self.assertFalse(await self.rows('SELECT * FROM p11_pve_completion'))

    async def test_crash_between_quit_transaction_and_departure_does_not_restore_quitter(self):
        players = await self.party()
        run = await self.enter_party(players)
        with patch.object(pve, '_save_jinling', side_effect=ValueError('departure interrupted')):
            with self.assertRaisesRegex(ValueError, 'departure interrupted'):
                await self.manager.intercept(players[-1].session, 'apply_quit_space', ())
        players = await self.reopen(players)
        self.assertIsNone(self.manager.instance_for_player(players[-1]))
        self.assertNotIn(run.jinling.task_id, self.tasks(players[-1]))
        resumed = self.manager.instance_for_player(players[0])
        self.assertIsNotNone(resumed)
        await self.minions(players[0], resumed)
        await self.hit(players[1], resumed, 999, 150)
        self.assertEqual(set(resumed.jinling.first[999]), {dmj._pid(p).hex() for p in players[:2]})
        self.assertTrue(resumed.jinling.first[999][dmj._pid(players[0]).hex()]['is_leader'])

    async def test_missing_checkpoint_removes_orphan_task_without_rewards(self):
        players = await self.party()
        run = await self.enter_party(players)
        await self.db.chat(store.atomic, pve._save_jinling, run.space_id, None)
        players = await self.reopen(players)
        self.assertFalse(self.manager.runs)
        self.assertFalse(await self.rows('SELECT * FROM p11_pve_completion'))
        for p in players:
            self.assertNotIn(run.jinling.task_id, self.tasks(p))
            self.assertNotIn(28, self.read(p, daily.DAY_PLAY)['play_times'])

    async def test_reject_under_level(self):
        players = await self.party(level=77)
        await self.request(players[0])
        self.assertEqual(players[0].sent[-1][1][1], dmj.ERR_LEVEL)
        self.assertFalse(self.manager.pending)

    async def test_reject_only_two(self):
        players = await self.party(n=2)
        await self.request(players[0])
        self.assertEqual(players[0].sent[-1][1][1], dmj.ERR_TEAM)
        self.assertFalse(self.manager.pending)

    async def test_quit_during_dialogue_never_pays_and_timeout_clears_task(self):
        players = await self.party()
        leader, member, last = players
        run = await self.enter_party(players)
        await self.finish_fight(leader, run)
        self.assertTrue(await self.manager.intercept(last.session, 'apply_quit_space', ()))
        self.assertNotIn(run.jinling.task_id, self.tasks(last))
        self.world.now += 3
        await self.manager.tick()
        self.assertNotIn(28, self.read(last, daily.DAY_PLAY)['play_times'])
        self.assertEqual(await self.rows('SELECT play FROM p11_pve_completion'), [(28,)] * 2)
        for p in players:
            p.pending = False
        self.world.now = at(7, 4, 58)
        again = await self.enter_party(players)
        self.assertEqual(again.deadline, at(7, 5))
        self.world.now = again.deadline
        self.assertFalse(pve.can_hit(self.world, member, next(iter(again.monsters.values()))))
        await self.manager.tick()
        self.assertEqual(again.phase, dmj.FAIL)
        self.assertFalse(self.manager.runs)
        for p in players:
            self.assertNotIn(again.jinling.task_id, self.tasks(p))
        self.assertEqual(await self.rows('SELECT play FROM p11_pve_completion'), [(28,)] * 2)

    async def test_two_real_completions_then_next_open_day(self):
        players = await self.party()
        for _ in range(2):
            run = await self.enter_party(players)
            await self.finish_fight(players[0], run)
            self.world.now += 3
            await self.manager.tick()
            for p in players:
                p.pending = False
        await self.request(players[0])
        self.assertEqual(players[0].sent[-1][1][1], 10419)
        self.assertFalse(self.manager.pending)
        self.world.now = at(6)
        run = await self.enter_party(players)
        await self.finish_fight(players[0], run)
        self.world.now += 3
        await self.manager.tick()
        for p in players:
            today = self.read(p, daily.DAY_PLAY)
            self.assertEqual(today['play_times'], {28: 1})
            self.assertEqual(today['play_liveness'], {28: 0})
            self.assertEqual(today['play_times_weekly'], {28: 3})
        self.assertEqual(await self.rows('SELECT play FROM p11_pve_completion'), [(28,)] * 9)


class Public(Case):
    async def restart(self):
        await self.manager.shutdown()
        self.new_manager()
        await self.manager.start()
        return self.manager.public

    async def query(self, player, name, *args):
        start = len(player.sent)
        async with player.lock:
            await pve.request(self.world, player, name, args)
        return [item for item in player.sent[start:] if item[0] != 'flush']

    async def hit(self, player, actor, amount):
        player.actor.body.spaceno = actor.body.point.scene
        self.assertTrue(pve.can_hit(self.world, player, actor))
        actor.body.attrs['HP'] = max(0, actor.body.attrs['HP'] - amount)
        await pve.record_hit(self.world, player, actor, amount)

    async def test_world_restart_hp_first_hit_mail_and_sale(self):
        player = await self.character()
        self.world.now = at(2, 19, 35)
        await self.manager.start()
        public = self.manager.public
        actor, = public.actors.values()
        player.view.members[actor.guid] = SimpleNamespace(actor=actor)
        eid = actor.entity.wire_id
        await self.hit(player, actor, 100)
        self.assertEqual(public.manager.hp, public.manager.hp_max - 100)
        rpc = await self.call(player, 'aggro_get_boss_first_hit_info', eid)
        self.assertEqual(rpc[-1][0], 'rpc_combat_get_boss_first_hit_info')
        self.assertEqual(rpc[-1][1][1][dmj._pid(player)]['is_leader'], True)
        public = await self.restart()
        actor, = public.actors.values()
        self.assertEqual((actor.entity.wire_id, actor.body.attrs['HP']), (eid, public.manager.hp_max - 100))
        self.assertEqual(public.manager.dealers[player.session.char.id].damage, 100)
        await self.hit(player, actor, public.manager.hp_max)
        self.assertFalse(public.actors)
        self.assertEqual(len(await self.rows("SELECT * FROM character_emails WHERE source='world_boss'")), 1)
        lots = public.manager.auction_entries()
        public = await self.restart()
        self.assertEqual(public.manager.auction_entries(), lots)
        self.assertFalse(public.actors)
        player.mail_login_task = object()
        await public.claim(player)
        await public.claim(player)
        self.assertEqual(sum(item[0] == 'rpc_email_receive_email' for item in player.sent), 1)
        self.assertEqual(self.read(player, daily.DAY_PLAY)['play_times'][7], 1)
        lot = lots[0]

        async def bid():
            sent = await self.query(player, 'world_boss_auction_bid', lot['id'].encode(),
                                    lot['price'], 1, lot['money_type'])
            return sent[-1][1][0]

        self.assertEqual(await bid(), pve.boss.MONEY_NOT_ENOUGH)
        await self.edit(player, lambda data: data['base'].update(black_coin=lot['price'] + 5))
        self.world.refuse_commits = True
        with self.assertRaisesRegex(ValueError, 'injected commit failure'):
            await bid()
        self.world.refuse_commits = False
        self.assertEqual(self.read(player, 'base')['black_coin'], lot['price'] + 5)
        self.assertEqual(public.manager.auction_entries(), lots)
        self.assertEqual(await bid(), 0)
        self.assertEqual(self.read(player, 'base')['black_coin'], 5)
        public = await self.restart()
        self.assertEqual(public.manager.auction_entries(), lots[1:])
        self.assertEqual(await bid(), pve.boss.SOLD_OUT)
        self.assertEqual(len(await self.rows("SELECT * FROM character_emails WHERE source='world_boss'")), 2)
        self.world.now += TW.get('world_boss_auction_misc', 1)['end_time']
        public = await self.restart()
        self.assertFalse(public.manager.auction_entries())
        self.assertEqual(await bid(), pve.boss.AUCTION_END)

    async def test_bandit_schedule_stages_and_restart(self):
        player = await self.character(78)
        self.world.now = at(2, 21, 29)
        self.world.monsters[5, 7] = object()
        await self.manager.start()
        self.assertFalse(self.manager.public.actors)
        self.world.now += 60
        stage = await self.query(player, 'bandit_boss_get_current_state')
        self.assertEqual(stage[0][1][2]['data']['stage'], pve.bandit.JUNIOR_ALREADY)
        public = self.manager.public
        expected = TW.get('bandit_boss_config', 1)['random_num']
        self.assertEqual(len(public.actors), expected)
        info = await self.query(player, 'bandit_boss_get_boss_info')
        self.assertEqual(len(info[0][1][2]['data']), expected)
        actor = next(iter(public.actors.values()))
        await self.hit(player, actor, 10)
        hp = actor.body.attrs['HP']
        public = await self.restart()
        actors = {a.template: a for a in public.actors.values()}
        self.assertEqual(actors[actor.template].body.attrs['HP'], hp)
        result = await self.query(player, 'bandit_boss_get_damage_info', actor.template)
        self.assertEqual(result[0][1][1], 0)
        for junior in actors.values():
            await self.hit(player, junior, junior.body.attrs['HP'])
        self.assertEqual(public.bandits.stage, pve.bandit.SENIOR_ALREADY)
        senior, = public.actors.values()
        await self.hit(player, senior, senior.body.attrs['HP'])
        public = await self.restart()
        self.assertFalse(public.actors)
        await public.claim(player)
        await public.claim(player)
        self.assertIn((5, 7), self.world.monsters)
        self.assertNotIn(28, self.read(player, daily.DAY_PLAY)['play_times'])
        self.assertEqual(self.read(player, daily.DAY_PLAY)['play_times'][62], expected + 1)
        self.assertEqual(len(await self.rows("SELECT * FROM character_emails WHERE source='bandit_boss'")),
                         expected + 1)
