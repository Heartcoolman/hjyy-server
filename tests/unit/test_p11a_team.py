"""TW 63.1.1.79 server-only draft. Real Registry, Teams, SQLite and locked tables.

As in test_p11a_dmj_pve, only the clock, visibility, transfers and network are
test doubles. Book models the two shared Teams hooks until the integration merge.
"""
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from hjyy.entities.avatar_members import imp_p11_team as routes
from hjyy.protocol.entity_id import new_id
from hjyy.services import battle_hits, combat, entrance_npcs, p11_spar as spar, p11_team as team
from hjyy.services import p11_team_dummy as dummy, teams
from hjyy.services.scene_catalog import SceneCatalog
from hjyy.sync import p11_team as sync, tw_permissions
from hjyy.sync.schema import View
from tests.unit import test_p11a_dmj_pve as base


def setUpModule():
    global TW, SCHEMA
    base.setUpModule()
    TW, SCHEMA = base.TW, sync.extend(base.SCHEMA)


def pid(p):
    return p.session.entity.wire_id


def root(p, key):
    return p.actor.properties.snapshot_root(key, View.OWNER)


def events(p, name):
    return [item[1] for item in p.sent if item[0] == name]


class Contract(unittest.TestCase):
    def test_registry_real_indices_fields_no_duplicate_route(self):
        names = base.harness.load_rpc_names(base.harness.rpc_tool.INSTALLED)
        for name, method in routes.ROUTES.items():
            index = base.harness.rpc_index.calculate_rpc_index(name)
            self.assertEqual(names[index], name)
            self.assertEqual(base.REGISTRY.by_index[index], name)
            actual = base.REGISTRY.by_name[name]
            self.assertEqual(actual.handler.__module__, routes.__name__)
            self.assertEqual(actual.signatures, method.signatures)
            self.assertEqual(actual.requires, 'catalog')
        self.assertEqual(len(routes.ROUTES), 31)
        for name in ('match_match', 'match_remove_match', 'team_set_auto_match',
                     'team_apply_teams', 'damage_stat_clear_self', 'apply_quit_space'):
            self.assertNotIn(name, routes.ROUTES)
        with patch.dict(tw_permissions._GROUPS, sync.PERMISSIONS_GROUPS):
            tw_permissions.verify_catalog(SCHEMA, TW)
        for key in sync.ROOTS:
            self.assertFalse(SCHEMA.children[key].allows(View.OBSERVER))

    def test_locked_entrances_and_real_monster_points_all_schools(self):
        catalog = SceneCatalog(TW)
        doors = list(dummy.entrances(TW))
        self.assertEqual(len(doors), 10)
        self.assertEqual(set(TW.get('dummy_stat_spaces', 1)['spaces']), set(range(810, 820)))
        schools = set()
        for entry in doors:
            point, npc = entrance_npcs.verify(catalog, *entry)
            row = TW.get('dummy_npcs', npc['npc_id'])
            schools.add(row['school'])
            desc, monster = dummy._point(TW, row['instance'])
            self.assertEqual(row, desc)
            self.assertEqual(point['npc'], row['no'])
            self.assertEqual(monster.number, row['monster'])
            self.assertEqual(monster.location.position,
                             TW.get(f"spaces.s{row['instance']}.monster", monster.serial)['position'])
            self.assertGreater(monster.attrs['HP'], 0)
        self.assertEqual(schools, TW.rows['school_show'].keys())

    def test_safe_region_edge_and_circle_are_distinct(self):
        for no in (5, 21, 28, 35, 47):
            region = next(r for r in TW.rows[f'spaces.s{no}.region'].values() if r.get('region_type') == 2)
            self.assertTrue(spar.locate(TW, no, region['region_coordinate'][0]).safe)
        circle = next(r for r in TW.rows['safe_area'].values() if r['space_no'] == 7)
        self.assertTrue(spar.locate(TW, 7, circle['center']).safe)
        self.assertFalse(spar.locate(TW, 7, (0, 0, 0)).safe)
        self.assertIsNone(spar.locate(TW, -1, (0, 0, 0)))


class Book(teams.Teams):
    def send(self, uid, *args, refresh=False):
        if refresh and uid in self.connections:
            group = self.by_member.get(uid)
            snapshot = group.snapshot(uid) if group else teams.empty()
            self.world.p11_team.project(uid, snapshot)
            self.connections[uid].queue.append((snapshot, args))
            return
        super().send(uid, *args, refresh=refresh)

    def offline(self, player):
        self.world.p11_team.offline(player)
        super().offline(player)


class Case(base.Case):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        world = self.world
        world.app.config.server_id = 1
        world.app.space = SimpleNamespace(occupants={})
        world.visits.instances = {n: new_id() for n in (2, 5, 7, 10, 11, 46, 74)}
        world.chat = SimpleNamespace(blocked_pair=lambda _a, _b: False)
        world.teams = self.book = Book(world)
        world.teams.clock = lambda: world.now
        self.manager = world.p11_team = team.Manager(world, clock=lambda: world.now)
        world.visits.is_dungeon = lambda n: world.p11_pve.supported(n) or self.manager.dummy.supported(n)

    async def login(self, char, *, guid):
        previous = base.sync.restore

        def restore(data):
            previous(data)
            return sync.restore(data)

        with patch.object(base, 'SCHEMA', SCHEMA), patch.object(base.sync, 'restore', restore):
            player = await super().login(char, guid=guid)
        player.session.app = self.world.app
        player.actor.body.id = char.id
        player.actor.body.spaceno = 7
        player.actor.body.position = (0., 0., 0.)
        player.space_id = None
        self.world.app.space.occupants[char.id] = char
        self.book.online(player)
        return player

    async def tick(self, *players):
        for p in players:
            async with p.lock:
                await self.manager.tick_locked(p)
                await self.book.tick_locked(p)

    def nearby(self, *players):
        for one in players:
            for peer in players:
                if one is not peer:
                    one.view.members[peer.actor.guid] = SimpleNamespace(actor=peer.actor)

    async def party(self, leader, *members):
        await self.call(leader, 'team_create', 5)
        group = self.book.by_member[pid(leader)]
        for member in members:
            await self.call(member, 'team_apply', group.tid, b'0', {})
            await self.call(leader, 'team_deal_apply', pid(member), b'0')
        await self.tick(leader, *members)
        return group

    async def relogin(self, player):
        self.book.offline(player)
        del self.world.players[player.actor.guid]
        return await self.login(player.session.char, guid=player.actor.guid)


class Party(Case):
    async def test_scheduler_uses_pending_applications_once(self):
        first, second, applicant = [await self.character(70, n) for n in (1, 2, 3)]
        a, b = await self.party(first), await self.party(second)
        await self.call(applicant, 'team_apply_teams', [a.tid, b.tid], [], b'0')
        await self.tick(first, second)
        self.assertNotIn(pid(applicant), self.book.by_member)
        await self.call(first, 'team_set_auto_match', 1)
        await self.call(second, 'team_set_auto_match', 1)
        await self.tick(second, first, applicant, first)
        self.assertIs(self.book.by_member[pid(applicant)], b)
        self.assertNotIn(pid(applicant), a.applications)
        self.assertEqual(b.slots.count(pid(applicant)), 1)
        self.assertEqual(len([evt for evt in events(applicant, 'team_event') if evt[0] == 9]), 1)

    async def test_match_school_specific_xiuwei_and_bad_nested_payload(self):
        first, applicant = await self.character(70), await self.character(60, 2)
        group = await self.party(first)
        await self.call(applicant, 'team_apply', group.tid, 0, {})
        score = root(applicant, 'attr')['XIUWEI']
        limits = {school: 0 for school in TW.rows['school_show']}
        limits[1] = score + 1
        await self.call(first, 'team_set_target_and_level', b'0', 1, 1, 80, [1], {'xiuwei_limit': limits})
        self.assertEqual(root(first, 'team')['base']['target_addition_info']['xiuwei_limit'], limits)
        await self.tick(first)
        self.assertNotIn(pid(applicant), self.book.by_member)
        await self.call(first, 'team_set_advance_conf', {'xiuwei_limit': {11: 1}})
        self.assertEqual(events(first, 'team_event')[-1][:2], (13, 12))
        self.assertEqual(group.base['target_addition_info']['xiuwei_limit'], limits)
        await self.call(first, 'team_set_advance_conf', {'xiuwei_limit': {1: score}})
        await self.tick(first)
        self.assertIs(self.book.by_member[pid(applicant)], group)

    async def test_scheduler_rechecks_limits_block_timeout_and_offline(self):
        first, applicant = await self.character(70), await self.character(60, 2)
        group = await self.party(first)
        await self.call(applicant, 'team_apply', group.tid, 0, {})
        await self.call(first, 'team_set_target_and_level', b'0', 1, 65, 80, [], {})
        await self.tick(first)
        self.assertNotIn(pid(applicant), self.book.by_member)
        await self.call(first, 'team_set_target_and_level', b'0', 1, 1, 80, [2], {})
        await self.tick(first)
        self.assertNotIn(pid(applicant), self.book.by_member)
        await self.call(first, 'team_set_target_and_level', b'0', 1, 1, 80, [], {})
        self.world.chat.blocked_pair = lambda *_: True
        await self.tick(first)
        self.world.chat.blocked_pair = lambda *_: False
        self.world.now += self.book.rules['apply_time']
        await self.tick(first)
        self.assertNotIn(pid(applicant), self.book.by_member)
        self.assertFalse(group.applications)
        await self.call(applicant, 'team_apply', group.tid, 0, {})
        self.book.offline(applicant)
        await self.tick(first)
        self.assertNotIn(pid(applicant), self.book.by_member)

    async def test_safe_answer_follow_stop_and_teleport_require_live_leader(self):
        leader, p = await self.character(), await self.character(number=2)
        await self.party(leader, p)
        self.nearby(leader, p)
        await self.call(p, 'team_check_leader_in_safe_area')
        self.assertEqual(events(p, 'team_check_leader_in_safe_area'), [(False,)])
        pos = next(row['center'] for row in TW.rows['safe_area'].values() if row['space_no'] == 7)
        leader.actor.body.position = pos
        await self.call(p, 'team_check_leader_in_safe_area')
        self.assertEqual(events(p, 'team_check_leader_in_safe_area')[-1], (True,))
        await self.call(p, 'team_set_to_leader')
        self.assertFalse(p.pending)
        await self.call(p, 'team_follow')
        await self.tick(leader)
        self.assertEqual(root(leader, 'team')['players_base'][pid(p)]['follow'], 1)
        self.assertEqual(events(p, 'team_event')[-1], (19, 1, dict(
            pid=pid(leader), nickname=leader.session.char.nickname, pos=list(pos), direct=True)))
        await self.call(p, 'team_set_to_leader')
        self.assertEqual(p.actor.body.position, pos)
        p.pending = False
        await self.call(p, 'team_stop_follow')
        await self.tick(leader)
        self.assertNotIn('follow', root(leader, 'team')['players_base'][pid(p)])
        await self.call(p, 'team_follow')
        await self.call(leader, 'team_stop_all_follow_state')
        self.assertNotIn(pid(p), self.manager.follows)
        self.book.offline(leader)
        await self.call(p, 'team_check_leader_in_safe_area')
        self.assertEqual(events(p, 'team_event')[-1][:2], (19, 11))
        self.assertEqual(len(events(p, 'team_check_leader_in_safe_area')), 2)

    async def test_recall_accepted_once_decline_and_changed_leader(self):
        leader, p, other = [await self.character(70, n) for n in (1, 2, 3)]
        await self.party(leader, p, other)
        leader.actor.body.position = (100., 0., 100.)
        await self.call(p, 'team_recall', pid(leader))
        self.assertEqual(events(p, 'team_event')[-1][:2], (1004, 7))
        await self.call(leader, 'team_recall_all')
        await self.tick(p, other)
        self.assertFalse(events(p, 'team_event')[-1][2]['leader_in_safe_area'])
        await self.call(other, 'team_deal_recall', 0)
        await self.call(p, 'team_deal_recall', 1)
        self.assertEqual(p.actor.body.position, leader.actor.body.position)
        self.assertNotIn(pid(other), self.manager.follows)
        p.pending = False
        await self.call(p, 'team_deal_recall', 1)
        self.assertEqual(events(p, 'team_event')[-1][:2], (1006, 1002))
        await self.call(leader, 'team_recall', pid(other))
        await self.call(leader, 'team_change_leader', pid(other))
        await self.tick(other, p)
        self.assertFalse(self.manager.follows)
        self.assertFalse(self.manager.recalls)

    async def test_merge_apply_has_real_members_reject_member_and_replay(self):
        a, b, c, d = [await self.character(70, n) for n in (1, 2, 3, 4)]
        dest, src = await self.party(a, b), await self.party(c, d)
        await self.call(c, 'team_apply_merge', dest.tid, b'0', {})
        await self.tick(a)
        req = root(a, 'team')['apply_data'][pid(c)]['team_info']
        self.assertEqual(req['tid'], src.tid)
        self.assertEqual([m['pid'] for m in req['members']], [pid(c), pid(d)])
        await self.call(b, 'team_deal_merge_apply', src.tid, b'0')
        self.assertEqual(events(b, 'team_event')[-1][:2], (46, 7))
        await self.call(a, 'team_deal_merge_apply', src.tid, b'0')
        await self.tick(b, c, d)
        self.assertTrue(all(self.book.by_member[pid(k)] is dest for k in (a, b, c, d)))
        self.assertNotIn(src.tid, self.book.groups)
        await self.call(a, 'team_deal_merge_apply', src.tid, b'0')
        self.assertEqual(len(dest.profiles), 4)
        self.assertEqual(events(a, 'team_event')[-1][:2], (46, 2))

    async def test_merge_invite_stale_after_change_and_decline(self):
        a, b, c = [await self.character(70, n) for n in (1, 2, 3)]
        dest, src = await self.party(a), await self.party(b, c)
        await self.call(a, 'team_invite_merge', pid(b), 1)
        await self.tick(b)
        self.assertEqual(events(b, 'team_event')[-1][2]['invite']['tid'], dest.tid)
        await self.call(b, 'team_deal_invite_merge', pid(a), b'1', {})
        self.assertIs(self.book.by_member[pid(b)], src)
        await self.call(a, 'team_invite_merge', pid(b), 1)
        await self.call(b, 'team_change_leader', pid(c))
        await self.call(c, 'team_deal_invite_merge', pid(a), b'0', {})
        self.assertEqual(events(c, 'team_event')[-1][:2], (1011, 1002))
        self.assertIs(self.book.by_member[pid(c)], src)
        await self.call(a, 'team_invite_merge', pid(c), 1)
        await self.call(c, 'team_deal_invite_merge', pid(a), b'0', {})
        self.assertIs(self.book.by_member[pid(c)], dest)


class Sparring(Case):
    async def start(self):
        first, second = await self.character(), await self.character(number=2)
        self.nearby(first, second)
        await self.call(first, 'qiecuo_invite', pid(second))
        await self.tick(second)
        invitation, = events(second, 'arena_do_event')[-1]
        self.assertEqual(invitation['event'], 27)
        self.assertEqual(invitation['data']['nickname'], first.session.char.nickname)
        await self.call(second, 'qiecuo_reply', 1)
        await self.tick(first)
        self.assertTrue(root(first, 'qiecuo')['is_in_qiecuo'])
        self.assertTrue(spar.can_damage(self.world, first, second))
        return first, second

    async def test_only_consented_pair_can_hit_real_health_and_result_once(self):
        first, second = await self.start()
        other = await self.character(number=3)
        self.nearby(first, second, other)
        hp = root(second, 'attr')['HP']
        battle = spar.battle_for(self.world, first)
        self.assertIsNone(spar.apply_damage(self.world, other, second, 5))
        self.assertIsNone(spar.apply_damage(self.world, first, other, 5))
        self.assertIsNone(spar.apply_damage(self.world, first, second, -1000))
        self.assertEqual(battle.hp[pid(second)], hp)
        self.assertEqual(spar.apply_damage(self.world, first, second, 1, skill_id=101)['hp'], hp - 1)
        self.assertTrue(spar.apply_damage(self.world, first, second, hp + 9, skill_id=101)['dead'])
        self.assertIsNone(spar.apply_damage(self.world, first, second, hp))
        await self.tick(first, second, first, second)
        self.assertFalse(root(first, 'qiecuo')['is_in_qiecuo'])
        self.assertEqual(root(second, 'attr')['HP'], hp)
        self.assertEqual(root(first, 'damage_stat_data')['xps']['sum_damage'], hp)
        self.assertEqual(root(second, 'damage_stat_data')['xps']['sum_taken_damage'], hp)
        for p in (first, second):
            results = [packet[0] for packet in events(p, 'arena_do_event') if packet[0]['event'] == 29]
            self.assertEqual(len(results), 1)
            self.assertEqual(results[0]['data']['win'][0]['pid'], pid(first))
            self.assertEqual(results[0]['data']['lose'][0]['pid'], pid(second))

    async def test_protected_area_change_disconnect_and_cooldown_on_login(self):
        first, second = await self.start()
        pos = next(row['center'] for row in TW.rows['safe_area'].values() if row['space_no'] == 7)
        second.actor.body.position = pos
        self.assertFalse(spar.can_damage(self.world, first, second))
        await self.tick(second, first)
        self.assertTrue(root(second, 'safe_area')['in_safe_area'])
        self.assertFalse(self.manager.spar.battles)
        second.actor.body.position = (0., 0., 0.)
        await self.tick(second)
        self.assertTrue(self.manager.spar.protected(second))
        self.world.now += TW.get('safe_area_config', 1)['protect_time']
        self.assertFalse(self.manager.spar.protected(second))
        first = await self.relogin(first)
        self.nearby(first, second)
        await self.call(first, 'qiecuo_invite', pid(second))
        self.assertEqual(events(first, 'arena_do_event')[-1][0]['errcode'], 19)
        self.world.now += TW.get('qiecuo_config', 1)['cd']
        await self.call(first, 'qiecuo_invite', pid(second))
        await self.call(second, 'qiecuo_reply', True)
        self.assertTrue(spar.can_damage(self.world, first, second))
        second = await self.relogin(second)
        await self.tick(first)
        self.assertFalse(spar.can_damage(self.world, first, second))
        self.assertFalse(root(first, 'qiecuo')['is_in_qiecuo'])

    async def test_pvp_flags_persist_without_allowing_open_attacks(self):
        first, second = await self.character(), await self.character(number=2)
        self.nearby(first, second)
        for name, default in sync.PVP.items():
            if name != 'state':
                option = 'pvp_mode' if name == 'attack_mode' else name
                await self.call(first, 'pvp_state_set_' + option, int(not default))
        await self.tick(second)
        self.assertEqual(events(second, 'pvp_state_rpc_change_pvp_mode_notify')[-1][0]['pid'], pid(first))
        self.assertFalse(spar.can_damage(self.world, first, second))
        await self.call(first, 'pvp_state_set_team_protection', 2)
        first = await self.relogin(first)
        self.assertFalse(root(first, 'pvp_state')['team_protection'])
        self.assertEqual(root(first, 'pvp_state')['attack_mode'], 1)
        self.assertTrue(root(first, 'pvp_state')['fightback_monster'])
        self.assertNotIn('pvp_state', first.actor.properties.snapshot(View.OBSERVER))

    async def test_expired_forged_declined_and_blocked_invitations(self):
        first, second = await self.character(), await self.character(number=2)
        self.nearby(first, second)
        await self.call(second, 'qiecuo_reply', 1)
        self.assertFalse(self.manager.spar.battles)
        self.world.chat.blocked_pair = lambda *_: True
        await self.call(first, 'qiecuo_invite', pid(second))
        self.assertEqual(events(first, 'arena_do_event')[-1][0]['errcode'], 18)
        self.world.chat.blocked_pair = lambda *_: False
        await self.call(first, 'qiecuo_invite', pid(second))
        self.world.now += TW.get('arena', 1)['qiecuo_enter_time']
        await self.call(second, 'qiecuo_reply', 1)
        self.assertFalse(self.manager.spar.battles)
        self.world.now += TW.get('qiecuo_config', 1)['cd']
        await self.call(first, 'qiecuo_invite', pid(second))
        await self.call(second, 'qiecuo_reply', 0)
        await self.call(second, 'qiecuo_reply', 1)
        self.assertFalse(self.manager.spar.battles)
        self.assertFalse(self.manager.spar.offers)

    async def test_failed_cooldown_commit_leaves_no_invite(self):
        first, second = await self.character(), await self.character(number=2)
        self.nearby(first, second)
        self.world.refuse_commits = True
        with self.assertRaises(ValueError):
            await self.call(first, 'qiecuo_invite', pid(second))
        self.assertFalse(self.manager.spar.offers)
        self.assertEqual(root(first, 'qiecuo')['cd_dict'], {})
        self.world.refuse_commits = False
        await self.call(first, 'qiecuo_invite', pid(second))
        self.assertIn(pid(second), self.manager.spar.offers)


class Stats(Case):
    async def test_trial_roster_and_damage_totals_coexist(self):
        player = await self.character(109)
        await self.party(player)
        actor = dummy._point(TW, 814)[1].create(self.world.app)
        self.manager.hit(player, actor, 20, 101)
        await self.tick(player)
        await self.call(player, 'rpc_start_choose_level_by_leader')
        self.assertEqual(root(player, 'team_nostub_data')['damage'], {pid(player): 20})
        self.manager.hit(player, actor, 5, 101)
        await self.tick(player)
        shared = root(player, 'team_nostub_data')
        self.assertEqual(shared['trial_week_max_level'], {pid(player): 0})
        self.assertEqual(shared['damage'], {pid(player): 25})

    async def test_real_deltas_and_team_leader_clear_without_client_amounts(self):
        first, second = await self.character(), await self.character(number=2)
        await self.party(first, second)
        actor = dummy._point(TW, 814)[1].create(self.world.app)
        self.manager.hit(first, actor, 20, TW.get('skill', '101_1'), critical=True)
        self.manager.hit(first, actor, 9, 101)
        self.manager.heal(first, second, 11, 101)
        self.manager.taken(second, actor, 19, 102701)
        await self.tick(first, second, first, second)
        self.assertEqual(root(first, 'team_nostub_data')['damage'][pid(first)], 29)
        info = root(first, 'damage_stat_data')
        detail = info['initiate_skill_data']['0_101']
        self.assertEqual([detail[k] for k in ('h_val', 'h_times', 'h_cri', 'h_max')], [29, 2, 1, 20])
        self.assertEqual(detail['targets'][actor.entity.wire_id]['nickname'], '木桩')
        self.assertEqual(info['xps']['sum_heal'], 11)
        self.assertEqual(root(second, 'damage_stat_data')['xps']['sum_taken_damage'], 19)
        simple = [x[0]['data'] for x in events(second, 'damage_stat_do_event')
                  if x[0]['event'] == 'EVENT_SYNC_PLAYER_SIMPLE_DATA']
        self.assertEqual(len(simple), 1)
        self.assertEqual(simple[0]['damage']['value'], 29)
        self.assertEqual(simple[0]['heal']['value'], 11)
        await self.call(second, 'damage_stat_clear_team')
        self.assertEqual(root(first, 'damage_stat_data')['xps']['sum_damage'], 29)
        await self.call(first, 'damage_stat_clear_team')
        await self.tick(first, second)
        for player in (first, second):
            info = root(player, 'damage_stat_data')
            self.assertFalse(info['initiate_skill_data'])
            self.assertFalse(info['bear_data'])
            self.assertEqual(info['xps']['sum_damage'], 0)
            self.assertEqual(info['xps']['sum_taken_damage'], 0)

    async def test_hide_disable_and_leave_stop_peer_delivery(self):
        first, second = await self.character(), await self.character(number=2)
        await self.party(first, second)
        actor = dummy._point(TW, 814)[1].create(self.world.app)
        await self.call(first, 'damage_stat_hide_self', 1)
        self.manager.hit(first, actor, 30, 101)
        await self.tick(second)
        self.assertEqual(root(second, 'team_nostub_data')['stat_hide_self'][pid(first)], 1)
        await self.call(first, 'damage_stat_hide_self', 0)
        await self.call(second, 'damage_stat_set_sync_flag', 0)
        self.manager.hit(first, actor, 20, 101)
        await self.call(second, 'damage_stat_set_sync_flag', 1)
        self.manager.hit(first, actor, 10, 101)
        await self.call(second, 'team_leave')
        await self.tick(second, first)
        self.assertFalse(events(second, 'damage_stat_do_event'))
        self.assertEqual(root(first, 'damage_stat_data')['xps']['sum_damage'], 60)


class Training(Case):
    async def doorway(self, number=1):
        player = await self.character(78, number)
        row = next(r for r in TW.rows['dummy_npcs'].values() if r['school'] == player.actor.body.school)
        entrance = TW.get(f"spaces.s{row['scene']}.npc", row['NPC_no'])
        player.actor.body.spaceno = row['scene']
        player.actor.body.position = entrance['position']
        return player, row

    async def enter(self, number=1):
        player, row = await self.doorway(number)
        self.assertTrue(await self.manager.dummy.intercept(player.session, 'apply_enter_space',
                                                           (row['instance'], b'', {})))
        self.assertTrue(player.pending)
        player.pending = False
        room = self.manager.dummy.instance_for_player(player)
        self.assertIsNotNone(room)
        actor, = room.monsters.values()
        return player, room, actor

    async def test_scoped_real_strike_count_and_one_timed_end(self):
        player, room, actor = await self.enter()
        await self.call(player, 'rpc_dummy_stat_start', 30, 1)
        self.assertEqual(events(player, 'rpc_dummy_stat_start'), [(0, 30)])
        player.actor.body.position = actor.body.position
        player.view.members[actor.guid] = SimpleNamespace(actor=actor)
        cast = combat.Cast(TW.get('skill', '101_1'), TW.get('skill_dmg', '101_1'),
                           101, 101, 1, actor.entity.wire_id, self.world.now + 1)
        point = TW.get('hit_points', '101_1_10101')
        before = actor.body.attrs['HP']
        async with player.lock:
            await battle_hits._strike(self.world, player, [actor], cast, point, self.world.now)
        actual = before - actor.body.attrs['HP']
        self.assertGreater(actual, 0)
        self.assertEqual(room.stat['sum_damage'], actual)
        await self.tick(player)
        stat = root(player, 'dummy_stat_data')
        self.assertEqual(stat['sum_damage'], actual)
        self.assertEqual(stat['cnt_hit'], 1)
        self.assertEqual(stat['skill_data'][101]['sum_damage'], actual)
        await self.call(player, 'rpc_dummy_stat_start', 60, 1)
        self.assertEqual(room.stat['sum_damage'], actual)
        self.world.now += 30
        # Damage after expiry must reach combat but never the completed trial.
        hp = actor.body.attrs['HP']
        async with player.lock:
            await battle_hits._strike(self.world, player, [actor], cast, point, self.world.now)
        self.assertLess(actor.body.attrs['HP'], hp)
        await self.tick(player, player)
        result, = events(player, 'rpc_dummy_stat_end')
        self.assertEqual(result[1]['sum_damage'], actual)
        self.assertEqual(result[1]['rank_damage'], 1)
        await self.call(player, 'rpc_dummy_stat_refresh_rank', 1, 30, actual + 1, 0)
        self.assertFalse(events(player, 'rpc_dummy_stat_refresh_rank'))
        await self.call(player, 'rpc_dummy_stat_refresh_rank', 1, 30, actual, 0)
        self.assertEqual(events(player, 'rpc_dummy_stat_refresh_rank'), [(0, [1, -1])])
        await self.call(player, 'rpc_dummy_stat_start', 30, 1)
        await self.call(player, 'rpc_dummy_stat_refresh_rank', 1, 30, actual, 0)
        self.assertEqual(events(player, 'rpc_dummy_stat_refresh_rank'), [(0, [1, -1])])

    async def test_deny_wrong_school_forged_ticket_distance_and_no_entry(self):
        player, row = await self.doorway()
        other = next(r for r in TW.rows['dummy_npcs'].values() if r['school'] != player.actor.body.school)
        dummies = self.manager.dummy
        for entry in ((row['instance'], b'bad', {}), (other['instance'], b'', {}),
                      (row['instance'], b'', {'hacked': True})):
            self.assertTrue(await dummies.intercept(player.session, 'apply_enter_space', entry))
            self.assertFalse(player.pending)
            self.assertFalse(dummies.rooms)
        player.actor.body.position = (0., 0., 0.)
        self.assertTrue(await dummies.intercept(player.session, 'apply_enter_space', (row['instance'], b'', {})))
        self.assertEqual(len(events(player, 'rpc_enter_space_back')), 4)
        await self.call(player, 'rpc_dummy_stat_start', 30, 1)
        self.assertFalse(events(player, 'rpc_dummy_stat_start'))
        self.assertFalse(await dummies.intercept(player.session, 'apply_enter_space', (2050, b'', {})))

    async def test_private_instance_death_replacement_reject_replay_and_relogin(self):
        first, room, actor = await self.enter()
        second, other, target = await self.enter(2)
        dummies = self.manager.dummy
        self.assertNotEqual(room.space_id, other.space_id)
        self.assertNotIn(target.guid, dummies.candidates_for(first))
        await self.call(first, 'rpc_dummy_stat_start', 30, 0)
        self.manager.hit(first, target, 100, 101)
        self.assertFalse(room.stat['sum_damage'])
        actor.body.attrs['HP'], actor.body.died = 0, self.world.now
        dummies.notify_monster_dead(room, actor)
        replacement, = room.monsters.values()
        self.assertIsNot(replacement, actor)
        self.assertEqual(replacement.body.attrs['HP'], room.point.attrs['HP'])
        dummies.notify_monster_dead(room, actor)
        self.assertEqual(list(room.monsters), [replacement.guid])
        self.manager.hit(first, actor, 150, 101)
        self.assertFalse(room.stat['sum_damage'])
        first = await self.relogin(first)
        self.assertNotIn(pid(first), dummies.rooms)
        self.assertIs(dummies.instance_for_player(second), other)
        self.assertEqual(root(first, 'dummy_stat_data')['sum_damage'], 0)

    async def test_manual_interruption_quit_and_time_limit(self):
        first, room, actor = await self.enter()
        await self.call(first, 'rpc_dummy_stat_start', 5, 1)
        self.assertIsNone(room.stat)
        await self.call(first, 'rpc_dummy_stat_start', 0, 0)
        self.manager.hit(first, actor, 7, 101)
        self.manager.heal(first, first, 5, 101)
        await self.call(first, 'rpc_dummy_stat_stop_manual')
        self.assertIsNone(room.stat)
        result = events(first, 'rpc_dummy_stat_end')[0][1]
        self.assertEqual((result['sum_heal'], result['time_limit']), (5, 0))
        self.assertEqual(root(first, 'dummy_stat_data')['time_limit'], 1)
        await self.call(first, 'rpc_dummy_stat_start', 0, 0)
        self.world.now += 7
        await self.call(first, 'rpc_dummy_stat_stop_manual')
        self.assertEqual(root(first, 'dummy_stat_data')['time_limit'], 7)
        self.assertFalse(self.manager.dummy.best)
        await self.call(first, 'rpc_dummy_stat_start', 60, 0)
        self.manager.hit(first, actor, 1, 101)
        self.assertTrue(await self.manager.dummy.intercept(first.session, 'apply_quit_space', ()))
        self.assertFalse(self.manager.dummy.best)
        self.assertEqual(first.actor.body.spaceno, room.home[0])
        self.assertFalse(self.manager.dummy.rooms)
        second, other, target = await self.enter(2)
        self.world.now = other.deadline
        await self.tick(second)
        self.assertTrue(second.pending)
        self.assertEqual(second.actor.body.spaceno, other.home[0])
        self.assertFalse(self.manager.dummy.rooms)
