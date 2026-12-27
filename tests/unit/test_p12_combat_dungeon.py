"""TW 63.1.1.79 server-only draft. Isolated players and SQLite, actual table rows,
character revisions, combat, quest flows, entity and RPC encoding. No sockets.
"""
import asyncio
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from hjyy.entities.avatar_members import imp_bot_leader, imp_p12_combat_dungeon as member
from hjyy.protocol.entity_id import new_id
from hjyy.services import battle_fields, battle_hits, boss_ai, dungeon, dungeon_cues, team_contract, teams
from hjyy.services import p12_combat_dungeon_gaps as service
from hjyy.services.dungeon_flow import DungeonFlow
from hjyy.services.visibility import Actor
from hjyy.sync import p12_combat_dungeon as sync, tw_permissions
from hjyy.sync.schema import View
from hjyy.sync.snapshot import creation_props
from tests.unit import test_p11a_team as team_fixture
from tests.unit.test_p11a_team import events, pid, root


def setUpModule():
    global TW, SCHEMA
    core = team_fixture.base
    core.harness.setUpModule()
    TW = core.TW = core.harness.TW
    core.SCHEMA = core.schema()
    team_fixture.SCHEMA = team_fixture.sync.extend(core.SCHEMA)
    SCHEMA = sync.extend(team_fixture.SCHEMA)


class Contract(unittest.TestCase):
    def test_permissions_and_signatures(self):
        with patch.dict(tw_permissions._GROUPS, sync.PERMISSIONS_GROUPS):
            tw_permissions.verify_catalog(SCHEMA, TW)
        self.assertEqual(len(member.ROUTES), 29)
        harness = team_fixture.base.harness
        catalog = harness.Registry(harness.load_rpc_names(harness.rpc_tool.INSTALLED)).current
        evidence = harness.RpcCatalog.load(harness.rpc_tool.EXPORT)
        indirect = set()
        for name, route in member.ROUTES.items():
            self.assertEqual(route.requires, 'catalog')
            self.assertEqual(catalog.by_name[name].wire_signatures, route.wire_signatures)
            self.assertEqual(catalog.by_name[name].handler.__module__, member.__name__)
            entry = evidence.get(harness.rpc_index.calculate_rpc_index(name))
            if entry is None:
                indirect.add(name)
            else:
                self.assertIn('C2S', entry.directions)
                self.assertLessEqual(route.signatures, set(entry.sampled_arities))
        self.assertEqual(indirect, {'mf_finish', 'mf_hit_none', 'combat_avatar_hit', 'combat_monster_hit',
                                    'bot_leader_leave_from_pause', 'bot_fellow_leave_from_pause'})
        for name, keys in (('mf_hit', ('a', 'd')), ('combat_monster_hit', ('d',)),
                           ('combat_avatar_hit', ('d',)), ('mf_effect', ('data',)), ('mf_finish', ('data',))):
            spec = member.ROUTES[name]
            self.assertEqual(spec.match_keywords(0, dict.fromkeys(reversed(keys))), keys)
            with self.assertRaises(ValueError):
                spec.match_keywords(len(keys), {})
        for scene in dungeon.SUPPORTED_SPACENOS:
            info = TW.get('fuben_rewards', scene)
            if info.get('can_daixin'):
                self.assertEqual(info['ziqiang_reward'], info['daixin_reward'])
        item = SCHEMA.children['player_setting_data'].children['friend_invite_only']
        self.assertEqual(int(item.flags), 4106)
        self.assertFalse(item.allows(View.OBSERVER))
        self.assertFalse(SCHEMA.children['instance_data'].children['rescued_week'].allows(View.OWNER))
        old = {'player_setting_data': {'friend_invite_only': 1}, 'instance_data': {'rescued_week': 1}}
        self.assertEqual(sync.restore(sync.restore(old))['player_setting_data']['friend_invite_only'], 1)

    def test_source_names_are_bidirectional_and_custom_rules_do_not_override_formal(self):
        self.assertEqual(len(TW.rows['damage_stat_spe']), 9)
        for key, row in TW.rows['damage_stat_spe'].items():
            self.assertEqual(service.damage_source(TW, key), (key, row['type_id'], row['type_name']))
            self.assertEqual(service.damage_source(TW, row['type_id']), service.damage_source(TW, key))
        self.assertIsNone(service.damage_source(TW, 0))
        self.assertEqual({n for n in dungeon.SUPPORTED_SPACENOS if service.supports_rescue(TW, n)}, {2085})
        self.assertFalse(service.supports_rescue(TW, 38))
        self.assertEqual(set(TW.rows['fuben_game_rule']), {1})
        inst = SimpleNamespace(spaceno=1, boss_in_combat=False, boss_actors={}, wipe_in_progress=False)
        self.assertTrue(service.revive_blocked(TW, inst, 0))
        self.assertFalse(service.revive_blocked(TW, inst, TW.get('fuben_game_rule', 1)['fuhuo_delay']))
        inst.spaceno = 2085
        self.assertFalse(service.revive_blocked(TW, inst, 0))


class Case(team_fixture.Case):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        world = self.world
        world.teams = self.book = teams.Teams(world)
        self.book.clock = lambda: world.now
        self.manager = world.p11_team = service.TeamManager(world, clock=self.book.clock)
        world.dungeons = self.rooms = service.DungeonManager(
            world, clock=self.book.clock, monotonic=self.book.clock)
        self.addAsyncCleanup(self.rooms.shutdown)
        world.visits.is_dungeon = lambda scene: world.dungeons.supported(scene) or world.p11_pve.supported(scene)
        world.visits.instances[9] = new_id()
        world.tables = SimpleNamespace(rows={'scenes': {}})
        world.candidates = lambda scene, **kw: {p.actor.guid: p.actor for p in world.players.values()
                                                if p.actor.body.spaceno == scene}

    async def login(self, char, *, guid):
        previous = team_fixture.sync.restore

        def load(data):
            previous(data)
            return sync.restore(data)

        with patch.object(team_fixture, 'SCHEMA', SCHEMA), patch.object(team_fixture.sync, 'restore', load):
            player = await super().login(char, guid=guid)
        body = player.actor.body
        body.body_type = char.body_type
        body.position = TW.get('scene_info', body.spaceno)['entrance']
        player.actor = Actor(player.session.entity, player.actor.properties, body)
        return player

    async def make(self, number, school=1):
        harness = team_fixture.base.harness
        account = await self.db.login(f'p12_player_{number}')
        scene = TW.get('scene_info', 7)
        char = harness.Character(new_id(), f'侠士{number}', 129, school,
                                 TW.get('school_show', school)['bodytype'][0], {}, 7,
                                 scene['entrance'], scene['orientation'], 1)
        await self.db.create(account, 1, char, b'')
        return await self.login(char, guid=number)

    async def roster(self, n=2, capacity=5, school=1):
        players = [await self.make(i + 1, school if not i else 1) for i in range(n)]
        self.book.create(pid(players[0]), capacity)
        group = self.book.by_member[pid(players[0])]
        for p in players[1:]:
            self.book.join(group, pid(p), team_contract.Event.APPLIED)
        await self.tick(*players)
        return players

    def instance(self, players, scene=2085):
        info, row = TW.get('scene_info', scene), TW.get('fuben_rewards', scene)
        team = self.book.by_member[pid(players[0])]
        inst = dungeon.DungeonInstance(
            new_id(), scene, team.tid, self.rooms._owner_key_for_player(players[0]),
            self.world.now, self.world.now + info['duration'], info['entrance'], info['orientation'],
            tuple(row['boss_no']), tuple(row['boss_bonus_individual']), tuple(row['boss_bonus_team']),
            row.get('one_time_bonus', 0), TW.get('instance_guide', scene).get('hard_level', 0),
            dungeon.period_limit(info), 129)
        self.rooms.instances[inst.space_id] = inst
        self.rooms.by_team[team.tid.hex()] = inst.space_id
        for p in players:
            body = p.actor.body
            inst.members[pid(p)] = body.spaceno, body.position, body.yaw
            inst.member_online[pid(p)], inst.member_guids[pid(p)] = True, p.actor.guid
            inst.members_in_space.add(pid(p))
            p.space_id, body.spaceno, body.position, body.yaw = inst.space_id, scene, inst.entrance, inst.orientation
            p.view.epoch += 1
            team.profiles[pid(p)] = self.book.profile(pid(p))
        self.rooms._sync_roster(inst)
        inst.flow = DungeonFlow.for_instance(self.world, inst)
        inst.flow.start(self.world, inst, self.world.now)
        self.rooms._build_monsters(inst)
        return inst

    def boss(self, inst, index=0):
        serial = next(k for k, row in inst.flow.monsters.items()
                      if row.get('monster_no') == inst.boss_numbers[index])
        return inst.flow._station(self.world, inst, serial)

    async def rpc(self, player, name, *args):
        method = member.ROUTES[name]
        n, kwargs = method.wire_signatures[0]
        self.assertEqual(len(args), n + len(kwargs))
        method.match_keywords(n, dict(zip(kwargs, args[n:])))
        return await method.handler(player.session, name, args)

    async def drain(self, *players):
        for p in players:
            async with p.lock:
                await self.manager.deliver(p)

    async def kill_member(self, player, mob):
        def die(data):
            data['attr']['HP'] = 0
            data['base']['dead_client_info'] = dict(
                is_monster=1, killer=mob.template, killer_id=mob.entity.wire_id)
        await self.edit(player, die)
        player.combat.dead = True

    async def begin(self, player, mob, number, sequence=1):
        body = player.actor.body
        player.view.members[mob.guid] = SimpleNamespace(actor=mob)
        body.position = mob.body.position
        data = [body.yaw, list(body.position), b'', 0, mob.entity.wire_id, b'', 0, 1, number, sequence, [], b'', []]
        async with player.lock:
            reason = await player.combat.begin(self.world, player, data, self.world.now)
        self.assertIsNone(reason)
        return player.combat.cast


class Rescue(Case):
    async def offer(self):
        caller, helper = await self.roster()
        inst = self.instance([caller, helper])
        await self.kill_member(caller, self.boss(inst))
        with patch.object(self.rooms.rng, 'random', return_value=0):
            await self.tick(caller)
        self.assertEqual(events(caller, service._RESCUE)[-1], ('check_confirm', 0, {}))
        return caller, helper, inst

    async def accepted(self):
        caller, helper, inst = await self.offer()
        self.assertTrue(await self.rpc(caller, 'instance_rescue_confirm', 1))
        await self.drain(helper)
        self.assertEqual(events(helper, service._RESCUE)[-1], ('rescuer_confirm', 0, {}))
        self.assertTrue(await self.rpc(helper, 'instance_rescue_rescuer_confirm', 1))
        await self.drain(caller)
        event, err, data = events(caller, service._RESCUE)[-1]
        self.assertEqual((event, err, data['pid']), ('rescuer_reply', 0, pid(helper)))
        self.assertIn('hostnum', data)
        self.assertIn('host_num', events(helper, service._RESCUE)[-1][2])
        return caller, helper, inst

    async def test_rescue_delayed_concurrent_completion_once_and_relogin(self):
        caller, helper, inst = await self.accepted()
        self.assertFalse(await self.rpc(caller, 'instance_rescue_success', 0, b''))
        self.assertFalse(await self.rpc(caller, 'instance_rescue_success', 1, b''))
        self.assertTrue(caller.combat.dead)
        before = [self.read(p, 'normal_stuffs_data') for p in (caller, helper)]
        self.world.now = self.rooms.rescues.pending[pid(helper)].ready_at
        result = await asyncio.gather(*(self.rpc(p, 'instance_rescue_success', i, b'')
                                        for p, i in ((helper, 1), (caller, 0), (caller, 0), (helper, 1))))
        self.assertEqual(sum(result), 2)
        self.assertFalse(caller.combat.dead)
        self.assertGreater(root(caller, 'attr')['HP'], 0)
        self.assertFalse(root(caller, 'base')['dead_client_info'])
        self.assertEqual([self.read(p, 'normal_stuffs_data') for p in (caller, helper)], before)
        await self.drain(caller, helper)
        for p in (caller, helper):
            self.assertEqual(events(p, service._RESCUE).count(('rescue_success', 0, {})), 1)
        saved = self.read(caller, 'instance_data')['rescued_week']
        self.assertEqual(saved, dungeon.weekly_reset_ts(self.world.now))
        self.assertNotIn('rescued_week', root(caller, 'instance_data'))
        caller = await self.relogin(caller)
        self.assertEqual(self.read(caller, 'instance_data')['rescued_week'], saved)
        self.assertFalse(await self.rpc(caller, 'instance_rescue_success', 0, b''))

    async def test_rollback_then_retry_does_not_mark_week_or_publish_early(self):
        caller, helper, _ = await self.accepted()
        self.world.now = self.rooms.rescues.pending[pid(caller)].ready_at
        await self.rpc(caller, 'instance_rescue_success', 0, b'')
        self.world.refuse_commits = True
        with self.assertRaisesRegex(ValueError, 'injected commit failure'):
            await self.rpc(helper, 'instance_rescue_success', 1, b'')
        self.assertEqual(self.read(caller, 'instance_data')['rescued_week'], 0)
        self.assertTrue(caller.combat.dead)
        self.assertEqual(root(caller, 'attr')['HP'], 0)
        self.assertNotIn(('rescue_success', 0, {}), events(helper, service._RESCUE))
        self.world.refuse_commits = False
        self.assertTrue(await self.rpc(helper, 'instance_rescue_success', 1, b''))
        self.assertFalse(caller.combat.dead)

    async def test_cancel_during_commit_keeps_hp_and_week_consistent(self):
        caller, helper, _ = await self.accepted()
        self.world.now = self.rooms.rescues.pending[pid(helper)].ready_at
        self.assertTrue(await self.rpc(helper, 'instance_rescue_success', 1, b''))
        committed, resume = asyncio.Event(), asyncio.Event()
        original = self.world.change_locked

        async def delay(*args, **kwargs):
            receipt = await original(*args, **kwargs)
            committed.set()
            await resume.wait()
            return receipt

        with patch.object(self.world, 'change_locked', delay):
            task = asyncio.create_task(self.rpc(caller, 'instance_rescue_success', 0, b''))
            await asyncio.wait_for(committed.wait(), timeout=5)
            task.cancel()
            resume.set()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertFalse(caller.combat.dead)
        self.assertGreater(root(caller, 'attr')['HP'], 0)
        self.assertFalse(self.rooms.rescues.pending)
        self.assertFalse(await self.rpc(helper, 'instance_rescue_success', 1, b''))
        self.assertEqual(self.read(caller, 'instance_data')['rescued_week'], dungeon.weekly_reset_ts(self.world.now))

    async def test_leaving_team_between_receipts_does_not_commit(self):
        caller, helper, _ = await self.accepted()
        self.world.now = self.rooms.rescues.pending[pid(helper)].ready_at
        self.assertTrue(await self.rpc(helper, 'instance_rescue_success', 1, b''))
        group = self.book.by_member[pid(caller)]
        self.book.leave(group, pid(helper), team_contract.Event.LEAVE)
        self.assertFalse(await self.rpc(caller, 'instance_rescue_success', 0, b''))
        self.assertTrue(caller.combat.dead)
        self.assertEqual(self.read(caller, 'instance_data')['rescued_week'], 0)

    async def test_helpers_race_once_on_the_same_request(self):
        caller, a, b = await self.roster(n=3)
        inst = self.instance([caller, a, b])
        await self.kill_member(caller, self.boss(inst))
        with patch.object(self.rooms.rng, 'random', return_value=0):
            await self.tick(caller)
        self.assertTrue(await self.rpc(caller, 'instance_rescue_confirm', 1))
        answers = await asyncio.gather(*(self.rpc(p, 'instance_rescue_rescuer_confirm', 1) for p in (a, b)))
        self.assertEqual(sum(answers), 1)
        other = (a, b)[answers.index(False)]
        self.assertFalse(await self.rpc(other, 'instance_rescue_success', 1, b''))
        self.assertNotIn(pid(other), self.rooms.rescues.pending)
        self.assertTrue(caller.combat.dead)

    async def test_accept_decline_and_offline(self):
        caller, helper, _ = await self.offer()
        other = await self.make(3)
        self.assertFalse(await self.rpc(other, 'instance_rescue_rescuer_confirm', 1))
        self.assertFalse(await self.rpc(helper, 'instance_rescue_rescuer_confirm', 1))
        self.assertTrue(await self.rpc(caller, 'instance_rescue_confirm', 1))
        self.assertFalse(await self.rpc(caller, 'instance_rescue_confirm', 1))
        self.assertTrue(await self.rpc(helper, 'instance_rescue_rescuer_confirm', 0))
        await self.drain(caller)
        self.assertEqual(events(caller, service._RESCUE)[-1][1], service.REFUSED)
        self.assertFalse(self.rooms.rescues.pending)

    async def test_offline_and_changed_epoch_forfeit_both_receipts(self):
        caller, helper, _ = await self.accepted()
        self.world.now = self.rooms.rescues.pending[pid(helper)].ready_at
        self.assertTrue(await self.rpc(helper, 'instance_rescue_success', 1, b''))
        helper = await self.relogin(helper)
        self.assertFalse(await self.rpc(caller, 'instance_rescue_success', 0, b''))
        self.assertFalse(self.rooms.rescues.pending)
        self.assertTrue(caller.combat.dead)

    async def test_out_of_range_or_boss_combat_cannot_revive(self):
        caller, helper, inst = await self.accepted()
        self.world.now = self.rooms.rescues.pending[pid(helper)].ready_at
        inst.boss_in_combat = True
        self.assertFalse(await self.rpc(helper, 'instance_rescue_success', 1, b''))
        self.assertTrue(caller.combat.dead)
        self.assertFalse(self.rooms.rescues.pending)


    async def test_distance_instance_and_exit_cancel_the_offer(self):
        caller, helper, inst = await self.accepted()
        self.world.now = self.rooms.rescues.pending[pid(helper)].ready_at
        helper.actor.body.position = self.boss(inst, -1).body.position
        self.assertFalse(await self.rpc(helper, 'instance_rescue_success', 1, b''))
        self.assertFalse(self.rooms.rescues.pending)
        self.assertEqual(root(caller, 'attr')['HP'], 0)

    async def test_no_unsolicited_claims_no_unearned_resurrection_and_timeout(self):
        caller, helper = await self.roster()
        inst = self.instance((caller, helper))
        self.assertFalse(await self.rpc(caller, 'instance_rescue_confirm', 1))
        self.assertFalse(await self.rpc(helper, 'instance_rescue_success', 1, b''))
        await self.kill_member(caller, self.boss(inst))
        with patch.object(self.rooms.rng, 'random', return_value=0):
            await self.tick(caller)
        self.world.now += TW.get('instance_rescue', 1)['request_for_help_count_down']
        self.assertFalse(await self.rpc(caller, 'instance_rescue_confirm', 1))
        self.assertEqual(events(caller, service._RESCUE)[-1], ('rescuer_reply', service.TIMED_OUT, {}))
        self.assertFalse(self.rooms.rescues.pending)


class Team(Case):
    async def test_private_invite_setting_rollback_relogin_and_friend_graph(self):
        sender, recipient = await self.make(1), await self.make(2)
        self.assertFalse(await self.rpc(recipient, 'rpc_team_set_invite_friend_only', -1))
        initial = recipient.actor.properties.snapshot(View.STORE)
        self.assertTrue(await self.rpc(recipient, 'rpc_team_set_invite_friend_only', 0))
        self.assertEqual(recipient.actor.properties.snapshot(View.STORE), initial)
        self.world.refuse_commits = True
        with self.assertRaisesRegex(ValueError, 'injected commit failure'):
            await self.rpc(recipient, 'rpc_team_set_invite_friend_only', 1)
        self.world.refuse_commits = False
        self.assertEqual(recipient.actor.properties.snapshot(View.STORE), initial)
        await self.edit(recipient, lambda d: d.setdefault('player_setting_data', {}).update(saved_run_mode=1))
        self.assertTrue(await self.rpc(recipient, 'rpc_team_set_invite_friend_only', 1))
        recipient = await self.relogin(recipient)
        self.assertEqual(root(recipient, 'player_setting_data')['friend_invite_only'], 1)
        self.assertEqual(root(recipient, 'player_setting_data')['saved_run_mode'], 1)
        self.assertNotIn('player_setting_data', recipient.actor.properties.snapshot(View.OBSERVER))
        with self.assertRaises(team_contract.Denied):
            await service.check_invite(self.world, sender, 'team_invite', (pid(recipient), 1))
        with self.assertRaises(team_contract.Denied):
            await service.check_invite(self.world, recipient, 'team_deal_invite', (pid(sender), b'0', {}))
        await service.check_invite(self.world, recipient, 'team_deal_invite', (pid(sender), b'1', {}))
        await self.db.chat(lambda db: db.execute('INSERT INTO friend_pairs (first_id, second_id) VALUES (?,?)',
                                                  sorted([sender.session.char.id, recipient.session.char.id])))
        await service.check_invite(self.world, sender, 'team_invite', (pid(recipient), 1))

    async def test_markers_are_leader_scoped_and_use_server_position(self):
        leader, peer = await self.roster()
        self.assertFalse(await self.rpc(leader, 'team_notify_position_set', 1))
        inst = self.instance((leader, peer), 2040)
        self.assertFalse(await self.rpc(peer, 'team_notify_position_set', 1))
        self.assertFalse(await self.rpc(leader, 'team_notify_position_set', 6))
        self.assertTrue(await self.rpc(leader, 'team_notify_position_set', 1))
        self.assertTrue(await self.rpc(leader, 'team_notify_position_set', 5))
        await self.drain(peer)
        positions = root(peer, 'team')['task_data']['notify_position']
        self.assertEqual(positions, {1: list(inst.entrance), 5: list(inst.entrance)})
        self.book.broadcast(self.book.by_member[pid(leader)])
        await self.drain(peer)
        self.assertEqual(root(peer, 'team')['task_data']['notify_position'], positions)
        self.assertNotIn('task_data', peer.actor.properties.snapshot_root('team', View.OBSERVER))
        self.assertTrue(await self.rpc(leader, 'team_notify_position_unset', 1))
        self.assertEqual(list(root(leader, 'team')['task_data']['notify_position']), [5])
        self.assertTrue(await self.rpc(leader, 'team_notify_position_clear'))
        await self.drain(peer)
        self.assertNotIn('notify_position', root(peer, 'team')['task_data'])

    async def test_treasure_requests_decline_accept_expiry_and_private_cave(self):
        requester, traveller = await self.roster()
        other = await self.make(3)
        self.assertFalse(await self.rpc(traveller, 'team_attend_to', pid(requester)))
        conf = TW.get('treasure_hunting', 0)
        scene = conf['gameplay_space_no']
        requester.actor.body.spaceno = scene
        requester.actor.body.position = TW.get('scene_info', scene)['entrance']
        self.assertFalse(await self.rpc(other, 'team_attend_to', pid(requester)))
        self.assertTrue(await self.rpc(traveller, 'team_attend_to', pid(requester)))
        position = (0, pid(requester), scene, self.world.visits.instances[scene], list(requester.actor.body.position))
        self.assertEqual(events(traveller, 'rpc_team_attend_to')[-1], position)
        for answer in (0, 1):
            self.assertTrue(await self.rpc(requester, 'team_request_attend', pid(traveller)))
            self.assertFalse(await self.rpc(requester, 'team_request_attend', pid(traveller)))
            await self.drain(traveller)
            self.assertEqual(events(traveller, 'rpc_team_request_attend')[-1], position)
            self.assertTrue(await self.rpc(traveller, 'team_reply_attend', pid(requester), answer))
            self.assertFalse(await self.rpc(traveller, 'team_reply_attend', pid(requester), answer))
            await self.drain(requester)
            self.assertEqual(events(requester, 'rpc_team_reply_attend')[-1], (0, pid(traveller), answer))
        await self.rpc(requester, 'team_request_attend', pid(traveller))
        self.world.now += self.book.rules['assist_timeout']
        self.assertFalse(await self.rpc(traveller, 'team_reply_attend', pid(requester), 1))
        self.assertEqual(len(events(traveller, 'rpc_team_request_attend')), 2)
        traveller.actor.body.spaceno = 1035
        traveller.space_id = traveller.session.char.id
        self.assertFalse(await self.rpc(traveller, 'team_attend_to', pid(requester)))
        traveller.actor.body.position = TW.get('scene_info', 1035)['entrance']
        self.assertTrue(await self.rpc(traveller, 'team_attend_to', pid(requester)))
        self.assertFalse(await self.rpc(requester, 'team_attend_to', pid(traveller)))
        self.assertEqual(traveller.actor.body.spaceno, 1035)

    async def test_stale_invitation_blocks_after_team_change(self):
        requester, traveller = await self.roster()
        requester.actor.body.spaceno = TW.get('treasure_hunting', 0)['gameplay_space_no']
        self.assertTrue(await self.rpc(requester, 'team_request_attend', pid(traveller)))
        group = self.book.by_member[pid(requester)]
        self.book.leave(group, pid(traveller), team_contract.Event.LEAVE)
        await self.drain(traveller)
        self.assertFalse(events(traveller, 'rpc_team_request_attend'))
        self.assertFalse(await self.rpc(traveller, 'team_reply_attend', pid(requester), 1))


class Dungeons(Case):
    async def test_assist_counts_include_zero_and_exclude_non_members_and_expired_weeks(self):
        a, b = await self.roster()
        inst = self.instance((a, b), 2042)
        other = await self.make(3)
        self.assertFalse(await self.rpc(other, 'instance_team_get_teammate_boss_reward_assist_num'))
        boss = inst.boss_numbers[0]
        await self.edit(a, lambda state: self.rooms.consume_boss(state, inst.spaceno, boss, self.world.now))
        self.assertTrue(await self.rpc(b, 'instance_team_get_teammate_boss_reward_assist_num'))
        event, code, counts = events(b, service._MODE)[-1]
        self.assertEqual((event, code), ('assist_num', 0))
        self.assertEqual(counts[pid(a)][boss], 1)
        self.assertEqual(counts[pid(b)], dict.fromkeys(inst.boss_numbers, 0))
        await self.edit(a, lambda d: d['drop_ascrip_data']['num_map'].update(
            {-dungeon.counter_key(TW, inst.spaceno, boss): dungeon.weekly_reset_ts(self.world.now) - 7 * 86400}))
        await self.rpc(b, 'instance_team_get_teammate_boss_reward_assist_num')
        self.assertEqual(events(b, service._MODE)[-1][2][pid(a)][boss], 0)
        a.space_id = new_id()
        await self.rpc(b, 'instance_team_get_teammate_boss_reward_assist_num')
        self.assertNotIn(pid(a), events(b, service._MODE)[-1][2])
        self.world.now = inst.expires_at
        self.assertFalse(await self.rpc(b, 'instance_team_get_teammate_boss_reward_assist_num'))

    async def test_daixin_mode_evidence_counts_team_and_leader(self):
        players = await self.roster(n=4, capacity=10)
        leader = players[0]
        pids = [pid(p) for p in players[1:]]
        name = 'rpc_instance_set_team_daixin_pids'
        self.assertFalse(await self.rpc(leader, name, 2081, pids))
        self.assertEqual(events(leader, service._MODE)[-1][1], service.NORMAL_MODE)
        await self.rooms.set_reward_mode(leader.session, 2, 2081, [])
        self.assertEqual(events(leader, service._MODE)[-1][:2], ('set_mode', 0))
        self.assertFalse(await self.rpc(players[1], name, 2081, pids))
        self.assertEqual(events(players[1], service._MODE)[-1][1], service.NOT_LEADER)
        for invalid in (pids[:2], pids[:2] + [new_id()], pids[:2] + pids[:1], pids * 3):
            self.assertFalse(await self.rpc(leader, name, 2081, invalid))
            self.assertEqual(events(leader, service._MODE)[-1][1], service.PID_LIMIT)
        self.assertTrue(await self.rpc(leader, name, 2081, pids))
        data = dict(mode=2, spaceno=2081, pids=pids)
        self.assertEqual(events(leader, service._MODE)[-1], ('change_pids', 0, data))
        await self.drain(*players)
        for player in players:
            self.assertEqual(root(player, 'team')['task_data']['inst_rw_md'], data)
        inst = self.instance(players, 2081)
        inst.boss_in_combat = True
        self.assertFalse(await self.rpc(leader, name, 2081, list(reversed(pids))))
        self.assertEqual(events(leader, service._MODE)[-1][1], service.IN_BATTLE)

    async def test_ring_does_not_vote_and_ui_receipt_does_not_change_flow(self):
        a, b = await self.roster()
        group = self.book.by_member[pid(a)]
        row = TW.get('fuben_confirm_data', 1)
        vote = dungeon.EntryVote(new_id(), 2040, pid(a), [a, b], self.world.now,
                                 self.world.now + row['queren_zhuangtai_chixu_shijian'], team_id=group.tid)
        self.rooms.pending_votes[vote.vote_id] = vote
        self.assertFalse(await self.rpc(a, 'rpc_instance_notify_enter_confirm', pid(b)))
        self.world.now += row['tixing_anniu_chuxian_shijian']
        self.assertTrue(await self.rpc(a, 'rpc_instance_notify_enter_confirm', pid(b)))
        self.assertFalse(await self.rpc(a, 'rpc_instance_notify_enter_confirm', pid(b)))
        await self.drain(b)
        self.assertEqual(events(b, 'rpc_instance_be_notify_by_enter_confirm'), [()])
        self.assertFalse(vote.votes)
        self.rooms.pending_votes.clear()
        inst = self.instance((a, b), 2040)
        before = set(inst.flow.fired)
        self.assertFalse(await self.rpc(a, 'rpc_instance_finish_ui', next(iter(before))))
        ticket = new_id()
        receipt = self.rooms.watch_ui(a, ticket)
        self.assertFalse(await self.rpc(b, 'rpc_instance_finish_ui', ticket))
        self.assertFalse(receipt.is_set())
        self.assertTrue(await self.rpc(a, 'rpc_instance_finish_ui', ticket))
        self.assertTrue(receipt.is_set())
        self.assertFalse(await self.rpc(a, 'rpc_instance_finish_ui', ticket))
        self.assertEqual(before, inst.flow.fired)
        self.assertFalse(inst.settled_bosses)
        self.assertFalse(inst.finish_at)

    async def test_bot_resume_requires_correct_role_and_timer(self):
        a, b = await self.roster()
        inst = self.instance((a, b), 2040)
        self.assertFalse(await self.rpc(b, 'bot_leader_enter_in_pause'))
        self.assertFalse(await self.rpc(a, 'bot_fellow_enter_in_pause'))
        self.assertFalse(await self.rpc(a, 'bot_leader_enter_in_pause'))
        await imp_bot_leader.start(a.session, 'bot_leader_start', ())
        self.assertTrue(await self.rpc(a, 'bot_leader_enter_in_pause'))
        self.assertTrue(await self.rpc(b, 'bot_fellow_enter_in_pause'))
        self.assertFalse(await self.rpc(a, 'bot_leader_leave_from_pause'))
        self.assertFalse(await self.rpc(b, 'bot_fellow_leave_from_pause'))
        before = len(events(a, 'bot_leader_operation'))
        await self.rooms._refresh_bot_leaders(inst)
        self.assertEqual(before, len(events(a, 'bot_leader_operation')))
        self.world.now += 2
        self.assertFalse(await self.rpc(a, 'bot_leader_leave_from_pause'))
        self.world.now += 1
        self.assertTrue(await self.rpc(a, 'bot_leader_leave_from_pause'))
        self.assertTrue(await self.rpc(b, 'bot_fellow_leave_from_pause'))
        self.assertEqual(before + 1, len(events(a, 'bot_leader_operation')))
        self.assertEqual(events(b, 'bot_fellow_enter'), [('stop',)])
        self.assertFalse(await self.rpc(a, 'bot_leader_leave_from_pause'))
        with patch.object(a.combat, 'in_battle', True):
            self.assertTrue(await self.rpc(a, 'bot_leader_enter_in_pause'))
            self.world.now += 3
            self.assertFalse(await self.rpc(a, 'bot_leader_leave_from_pause'))
            self.world.now += TW.get('dungeon_bot_config', 1)['zhandouhuifu_shijian'] - 3
            self.assertTrue(await self.rpc(a, 'bot_leader_leave_from_pause'))

    async def test_unmatched_payloads_leave_all_character_snapshots_and_rooms_unchanged(self):
        p = await self.make(1)
        before = self.store(p)
        for name, method in member.ROUTES.items():
            n, keys = method.wire_signatures[0]
            with self.subTest(name=name):
                self.assertFalse(await self.rpc(p, name, *([None] * (n + len(keys)))))
        self.assertEqual(before, self.store(p))
        self.assertFalse(self.rooms.instances)
        self.assertFalse(self.rooms.auctions)
        self.assertFalse(self.manager.stats.sheets)
        self.assertFalse(self.manager.fields.by_owner)

    async def test_manual_roll_requires_the_frozen_recipient_in_the_same_copy(self):
        a, b = await self.roster()
        inst = self.instance((a, b), 2040)
        item = TW.get('instance_guide', inst.spaceno)['clear_stuff_no']
        roll = await self.rooms.start_roll(inst, inst.boss_numbers[0], item, 1, [pid(a), pid(b)])
        with patch.dict(roll.recipients, {pid(a): b.session.char.id}):
            await self.rooms.roll_vote(a.session, roll.vote_id, dungeon.ROLL_GREED)
        self.assertFalse(roll.choices)
        with patch.object(a, 'space_id', self.world.visits.instances[7]):
            await self.rooms.roll_vote(a.session, roll.vote_id, dungeon.ROLL_GREED)
        self.assertFalse(roll.choices)
        await self.rooms.roll_vote(a.session, roll.vote_id, dungeon.ROLL_GREED)
        self.assertEqual(roll.choices[pid(a)][0], dungeon.ROLL_GREED)
        await self.rooms.roll_vote(a.session, roll.vote_id, dungeon.ROLL_ABSTAIN)
        self.assertEqual(roll.choices[pid(a)][0], dungeon.ROLL_GREED)

    async def test_bot_automatic_roll_uses_real_timer_first_and_existing_choice_once(self):
        players = await self.roster()
        a, b = players
        inst = self.instance(players, 2040)
        await imp_bot_leader.start(a.session, 'bot_leader_start', ())
        conf = TW.get('fuben_bot_roll_config', 1)
        item = TW.get('instance_guide', inst.spaceno)['clear_stuff_no']
        roll = await self.rooms.start_roll(inst, inst.boss_numbers[0], item, 1, [pid(a), pid(b)])
        self.assertEqual(roll.timeout, conf['roll_time'])
        await self.rooms._auto_roll(inst, roll.started_at)
        self.assertFalse(roll.choices)
        await self.rpc(a, 'bot_leader_enter_in_pause')
        await self.rooms._auto_roll(inst, roll.started_at + conf['auto_time'])
        self.assertFalse(roll.choices)
        self.world.now += TW.get('dungeon_bot_config', 1)['zhandouhuifu_shijian']
        await self.rpc(a, 'bot_leader_leave_from_pause')
        self.world.refuse_commits = True
        with self.assertRaisesRegex(ValueError, 'injected commit failure'):
            await self.rooms._auto_roll(inst, roll.started_at + conf['auto_time'])
        self.world.refuse_commits = False
        self.assertFalse(roll.choices)
        self.assertFalse(roll.vote_data)
        self.assertFalse(root(a, 'roll_votes')[roll.vote_id]['votes'])
        await self.rooms._auto_roll(inst, roll.started_at + conf['auto_time'])
        self.assertEqual(set(roll.choices), {pid(a)})
        result = dict(roll.choices)
        await self.rooms._auto_roll(inst, roll.started_at + conf['auto_time'] + 1)
        self.assertEqual(roll.choices, result)
        self.assertFalse(roll.settled)
        self.assertNotIn(pid(b), roll.choices)

    async def test_real_terminal_lot_not_a_roll_and_idempotent_in_two_sessions(self):
        players = await self.roster(capacity=10)
        a, b = players
        inst = self.instance(players, 2127)
        boss = inst.boss_numbers[-1]
        inst.payouts[boss] = ({pid(p): {} for p in players}, [], [])
        before = self.read(a, 'normal_stuffs_data')
        mob = self.boss(inst, -1)
        inst.settling.add(boss)
        with patch.object(self.rooms.rng, 'random', return_value=0) as draw:
            self.rooms._open_lots(inst, boss, mob)
            self.assertFalse(self.rooms.auctions)
            mob.body.attrs['HP'], mob.body.died = 0, self.world.now
            self.rooms._open_lots(inst, boss, mob)
            self.rooms._open_lots(inst, boss, mob)
            self.assertEqual(draw.call_count, 1)
        await self.drain(a, b)
        lot = events(a, 'team_start_auction_notify')[-1][0][0]
        self.assertEqual(lot['serial_id'], 2010)
        self.assertEqual(lot['end_time'] - lot['start_time'], TW.get('guild_auction', 2010)['time'])
        uid = lot['id']
        other = await self.make(3)
        self.assertFalse(await self.rpc(other, 'auction_fuben_give_up', uid))
        self.assertFalse(await self.rpc(a, 'auction_fuben_give_up', new_id()))
        self.assertTrue(await self.rpc(a, 'auction_fuben_give_up', uid))
        self.assertTrue(await self.rpc(a, 'auction_fuben_give_up', uid))
        await self.drain(b)
        responses = events(b, 'auction_rpc_event')
        self.assertEqual([r[1]['event'] for r in responses], [13])
        self.assertEqual(list(responses[0][1]['data']['give_up_info']), [pid(a)])
        self.rooms.on_player_offline(b)
        b = await self.relogin(b)
        b.actor.body.spaceno, b.space_id = inst.spaceno, inst.space_id
        b.actor.body.position = inst.entrance
        inst.member_online[pid(b)] = True
        await self.tick(b)
        resumed, = events(b, 'team_start_auction_notify')
        self.assertEqual(resumed[0][0]['id'], uid)
        self.assertIn(pid(a), resumed[0][0]['give_up_info'])
        self.assertTrue(await self.rpc(b, 'auction_fuben_give_up', uid))
        self.assertTrue(events(b, 'auction_rpc_event')[-1][1]['data']['auctions'][0]['finish_bid'])
        self.assertFalse(inst.active_rolls)
        self.assertEqual(before, self.read(a, 'normal_stuffs_data'))


class Combat(Case):
    async def test_paid_cast_server_damage_first_hit_and_no_duplicate_regular_cue(self):
        p, peer = await self.roster()
        inst = self.instance((p, peer), 2040)
        target = self.boss(inst)
        eid = target.entity.wire_id
        cast = await self.begin(p, target, 101)
        point = TW.get('hit_points', '101_1_10101')
        d = [pid(p), cast.row['id'], point['sid'].encode(), list(target.body.position),
             target.body.yaw, [[target.body.attrs['HP_MAX'], eid]], []]
        before = target.body.attrs['HP']
        self.assertFalse(await self.rpc(peer, 'combat_avatar_hit', d))
        self.assertFalse(await self.rpc(p, 'combat_avatar_hit', [pid(peer)] + d[1:]))
        pos = p.actor.body.position
        p.actor.body.position = inst.entrance
        self.assertFalse(await self.rpc(p, 'combat_avatar_hit', d))
        p.actor.body.position = pos
        target.body.died = self.world.now
        self.assertFalse(await self.rpc(p, 'combat_avatar_hit', d))
        target.body.died = None
        self.assertEqual(target.body.attrs['HP'], before)
        self.assertTrue(await self.rpc(p, 'combat_avatar_hit', d))
        damage = before - target.body.attrs['HP']
        self.assertGreater(damage, 0)
        self.assertLess(damage, before)
        self.assertFalse(await self.rpc(p, 'combat_avatar_hit', d))
        async with p.lock:
            error = await battle_hits.report(self.world, p, (
                cast.tid + 1, [*d[1:6], eid], {}), self.world.now)
        self.assertEqual(error, 'invalid_hit_point')
        self.assertEqual(target.body.attrs['HP'], before - damage)
        self.assertTrue(await self.rpc(p, 'aggro_get_exact_boss_first_hit_info', eid))
        result = events(p, 'rpc_combat_get_boss_first_hit_info')[-1]
        self.assertEqual(result[0], eid)
        self.assertEqual(set(result[1]), {pid(p), pid(peer)})
        self.assertTrue(result[1][pid(p)]['is_leader'])
        self.assertFalse(await self.rpc(peer, 'aggro_get_exact_boss_first_hit_info', eid))
        await self.tick(p, peer)
        self.assertEqual(root(p, 'damage_stat_data')['xps']['sum_damage'], damage)
        self.assertFalse(inst.killed_bosses)
        self.assertFalse(inst.settled_bosses)

    async def test_skill_sequence_expiration_cooldown_and_reject_unauthorized_target(self):
        p, peer = await self.roster()
        inst = self.instance((p, peer), 2040)
        target = self.boss(inst)
        cast = await self.begin(p, target, 101)
        eid = target.entity.wire_id
        body = p.actor.body
        d = [pid(p), 101, b'101_1_10101', list(body.position), body.yaw, [[eid]], []]
        hp = target.body.attrs['HP']
        for invalid in (d[:-1], [*d[:5], [[eid], [eid]], []], [*d[:5], [[pid(peer)]], []],
                        [pid(p), 101, b'133_1_13303', *d[3:]]):
            self.assertFalse(await self.rpc(p, 'combat_avatar_hit', invalid))
        p.combat.deadlines[cast.main] = cast.expiry
        self.assertFalse(await self.rpc(p, 'combat_avatar_hit', d))
        p.combat.deadlines.clear()
        p.combat.pending_cd = None
        self.assertFalse(await self.rpc(p, 'combat_avatar_hit', d))
        p.combat.pending_cd = cast.main
        self.world.now = cast.expiry
        self.assertFalse(await self.rpc(p, 'combat_avatar_hit', d))
        self.assertEqual(target.body.attrs['HP'], hp)
        self.assertFalse(cast.points)

    async def test_receipt_for_actual_monster_skill_never_repeats_damage(self):
        p, = await self.roster(n=1)
        inst = self.instance((p,), 2040)
        flow = inst.flow
        self.assertFalse(inst.monsters)
        for serial in (50, 1, 20, *flow.events[62]['check_trap_id']):
            self.assertIn(serial, flow._active_trap_serials())
            self.world.now += flow.traps[serial].get('jiaohu_shijian', 0.)
            self.assertTrue(flow.trigger_trap(self.world, inst, serial, now=self.world.now))
            flow.pump(self.world, inst, self.world.now)
            if serial == 50:
                self.world.now += flow.events[132]['next_event_delay'][0]
                flow.pump(self.world, inst, self.world.now)
        self.world.now += flow.events[62]['next_event_delay'][0]
        flow.pump(self.world, inst, self.world.now)
        self.assertEqual(set(inst.by_serial), set(flow.events[3]['monster_id_released']))
        mob = next(m for m in inst.monsters.values() if m.body.point.attack
                   and m.template not in inst.boss_numbers)
        p.view.members[mob.guid] = SimpleNamespace(actor=mob)
        p.actor.body.position = mob.body.position
        mob.body.target = pid(p)
        skill, point, *_ = mob.body.point.attack
        data = [mob.entity.wire_id, skill['id'], point['sid'].encode(), list(mob.body.position),
                mob.body.yaw, [[pid(p)]], []]
        hp = root(p, 'attr')['HP']
        self.assertFalse(await self.rpc(p, 'combat_monster_hit', data))
        self.assertEqual(root(p, 'attr')['HP'], hp)
        async with p.lock:
            await battle_hits.monster_strike(self.world, p, mob, self.world.now)
        attack = mob.body.boss_state.animation
        offset, _, key = next(c for c in attack.events if c[1] == dungeon_cues.HIT)
        self.assertEqual(root(p, 'attr')['HP'], hp)
        self.assertFalse(await self.rpc(p, 'combat_monster_hit', data))
        self.world.now += offset
        await boss_ai.tick(self.world, inst, self.world.now)
        data[2] = TW.get('hit_points', f"{skill['id']}_1_{key}")['sid'].encode()
        after = root(p, 'attr')['HP']
        self.assertLess(after, hp)
        self.assertTrue(await self.rpc(p, 'combat_monster_hit', data))
        self.assertFalse(await self.rpc(p, 'combat_monster_hit', data))
        self.assertEqual(root(p, 'attr')['HP'], after)

    async def test_special_source_history_and_negative_unknown_rejection(self):
        p, peer = await self.roster()
        inst = self.instance((p, peer), 2040)
        actor = self.boss(inst)
        key = TW.get('damage_stat_spe', 1)['type_id']
        points = TW.get('damage_stat_conf', 1)['history_num']
        for i in range(points + 1):
            self.manager.hit(p, actor, i + 1, key)
            self.manager.stats.clear(pid(p))
        history = self.manager.stats.history[pid(p)]
        self.assertEqual(len(history), points)
        self.assertEqual(history[0].totals['damage'], 2)
        self.manager.hit(p, actor, 1, key)
        self.manager.hit(p, actor, 1, min(TW.rows['damage_stat_spe_from_type']) - 1)
        await self.tick(p, peer)
        self.assertEqual(root(p, 'damage_stat_data')['xps']['sum_damage'], 1)
        self.assertEqual(root(p, 'damage_stat_data')['initiate_skill_data'][f'0_{key}']['skill_id'], key)

    async def test_guild_trial_real_airwall(self):
        p = await self.make(1)
        scene = TW.get('guild_guest_fuben', 1)
        row = TW.get('spaces.s1070.bossArea', 1)
        self.assertEqual(row['related_boss_no'], scene['boss_id'])
        p.actor.body.spaceno = scene['space_id']
        mob = SimpleNamespace(template=scene['boss_id'])
        self.assertFalse(service._guest_area(TW, p, mob))
        p.actor.body.position = TW.get('scene_info', scene['space_id'])['entrance']
        self.assertTrue(service._guest_area(TW, p, mob))


class Magic(Case):
    async def cast_field(self, school, skill, number):
        player, peer = await self.roster(school=school)
        inst = self.instance((player, peer), 2040)
        target = self.boss(inst)
        cast = await self.begin(player, target, skill)
        data = [b'', number, 1, b'', b'', b'', b'', b'', cast.target, b'',
                b'create_1', cast.yaw, list(player.actor.body.position), skill, []]
        self.assertIsNone(battle_fields.create(self.world, player, data, self.world.now))
        zone, = player.combat.fields
        if not self.manager.field_candidates(player):  # standalone worktree before public hook
            self.manager.remember_field(player, zone, data)
        entity, = self.manager.field_candidates(player).values()
        self.assertEqual(entity.entity.kind, 'MagicFieldEntity')
        audience = entity.properties.join('field-owner', player.view.epoch, player.actor.guid)
        batch = entity.properties.prepare(audience)
        self.assertEqual(batch.snapshot['arbiter']['arbiters'], [pid(player)])
        self.assertNotIn('skill_seq_id', batch.snapshot)
        entity.entity.create(creation_props(entity.properties, batch, position=entity.transform()), local=True)
        self.assertFalse(self.manager.field_candidates(peer))
        self.assertEqual(battle_fields.create(self.world, player, data, self.world.now), 'duplicate_magic_field')
        return player, peer, target, zone, entity.entity.wire_id

    async def test_server_pulse_only_once_position_effect_finish_and_epoch(self):
        p, peer, mob, zone, uid = await self.cast_field(3, 320, 320001)
        data = [uid, zone.row['no'], list(zone.center), zone.yaw, [[mob.entity.wire_id]], {}]
        finish = [uid, b'finish_0', list(zone.center)]
        before = mob.body.attrs['HP']
        self.assertFalse(await self.rpc(p, 'mf_hit', b'hit_0', data))
        self.assertFalse(await self.rpc(p, 'mf_finish', finish))
        self.assertFalse(await self.rpc(peer, 'mf_hit', b'hit_0', data))
        self.world.now = zone.start + zone.timers[0] + .001
        self.assertFalse(await self.rpc(p, 'mf_hit', b'finish_0', data))
        self.assertFalse(await self.rpc(p, 'mf_hit_none', uid, []))
        real = mob.body.position
        mob.body.position = TW.get('scene_info', 2040)['entrance']
        self.assertFalse(await self.rpc(p, 'mf_hit', b'hit_0', data))
        mob.body.position = real
        self.assertEqual(mob.body.attrs['HP'], before)
        self.assertTrue(await self.rpc(p, 'mf_hit', b'hit_0', data))
        after = mob.body.attrs['HP']
        self.assertLess(after, before)
        self.assertFalse(await self.rpc(p, 'mf_hit', b'hit_0', data))
        self.assertFalse(await self.rpc(p, 'mf_hit', b'hit_1', data))
        self.assertFalse(await self.rpc(p, 'mf_finish', finish))
        self.assertFalse(await self.rpc(p, 'mf_effect', [uid, b'', b'', b'']))
        effect = [uid, zone.row['js_effect'].encode(), b'', b'']
        self.nearby(p, peer)
        self.assertFalse(self.manager.field_candidates(peer))
        peer.view.members[mob.guid] = SimpleNamespace(actor=mob)
        visible, = self.manager.field_candidates(peer).values()
        self.assertEqual(visible.entity.wire_id, uid)
        self.assertEqual(visible.properties.snapshot(View.OBSERVER)['owner_tag'], 8)
        cursor = p.actor.stream.cursor
        self.assertTrue(await self.rpc(p, 'mf_effect', effect))
        self.assertFalse(await self.rpc(p, 'mf_effect', effect))
        packet, = p.actor.stream.since(cursor, own=False)
        self.assertEqual(packet.number, service.sync_event('MFEffect'))
        self.assertEqual(packet.data, {'mf_id': uid, 'effect': zone.row['js_effect']})
        self.assertFalse(list(p.actor.stream.since(cursor, own=True)))
        self.assertEqual(after, mob.body.attrs['HP'])
        self.world.now = zone.start + zone.timers[-1] + .001
        self.assertFalse(await self.rpc(p, 'mf_hit', b'hit_0', data))
        self.assertTrue(await self.rpc(p, 'mf_hit', b'hit_1', data))
        self.assertLess(mob.body.attrs['HP'], after)
        self.assertTrue(await self.rpc(p, 'mf_finish', finish))
        self.assertFalse(await self.rpc(p, 'mf_finish', finish))
        self.assertFalse(self.manager.field_candidates(p))

    async def test_hit_none_cannot_suppress_a_real_hit_or_reuse_a_stale_field(self):
        p, _, mob, zone, uid = await self.cast_field(3, 320, 320001)
        self.world.now += zone.timers[0] + .001
        self.assertFalse(await self.rpc(p, 'mf_hit_none', uid, []))
        hp = mob.body.attrs['HP']
        mob.body.position = TW.get('scene_info', 2040)['entrance']
        self.assertTrue(await self.rpc(p, 'mf_hit_none', uid, []))
        self.assertFalse(await self.rpc(p, 'mf_hit_none', uid, []))
        self.assertEqual(zone.index, 1)
        p.view.epoch += 1
        self.assertFalse(await self.rpc(p, 'mf_finish', [uid, b'finish_0', list(zone.center)]))
        self.assertFalse(self.manager.field_candidates(p))
        self.assertEqual(mob.body.attrs['HP'], hp)

    async def test_additional_point_must_match_field_target_and_owner(self):
        p, peer, mob, zone, uid = await self.cast_field(9, 905, 905001)
        key = zone.row['triggerarea_hitpoint']
        self.assertEqual(TW.get('hit_points', f'905_1_{key}')['damage_pct'], 0)
        hp = mob.body.attrs['HP']
        data = [uid, zone.row['no'], 1, pid(p), uid, mob.entity.wire_id,
                0, key, b'addtionhit_0', list(zone.center)]
        name = 'mf_addition_create_hitpoint_or_buff'
        for index, wrong in ((0, new_id()), (1, 320001), (2, 2), (3, pid(peer)), (4, pid(p)),
                             (5, pid(peer)), (6, 3020), (7, 10101), (8, b'hit_0')):
            fake = data.copy()
            fake[index] = wrong
            self.assertFalse(await self.rpc(p, name, fake))
        self.assertTrue(await self.rpc(p, name, data))
        self.assertFalse(await self.rpc(p, name, data))
        data[8] = b'addtionhit_1'
        self.assertFalse(await self.rpc(p, name, data))
        self.assertEqual(mob.body.attrs['HP'], hp)
        self.assertNotIn(3020, mob.body.effects)
        self.assertIn(key, zone.cast.points)

    async def cooperative_field(self, branch):
        p, peer, second = await self.roster(n=3, school=3)
        inst = self.instance((p, peer, second), 2040)
        mob = self.boss(inst)
        row = TW.get('zongpai_base', branch)
        variant = row['zongpai_no']

        def select(state):
            state['zongpai'] = {'ID': row['zongpai_id'], 'No': variant}
            state['skills'][323]['zongpai_no'] = variant

        await self.edit(p, select)
        cast = await self.begin(p, mob, 323)
        self.assertEqual(cast.zongpai_no, variant)
        args = [b'', 323004, 1, b'', b'', b'', b'', b'', cast.target, b'',
                b'create_1', cast.yaw, list(p.actor.body.position), 323, []]
        valid = TW.get('zongpai_replace_mf', (323004, variant))['replace']
        invalid = TW.get('zongpai_replace_mf', (323004, 3 - variant))['replace']
        field = TW.get('magic_fields', f'{valid}_1')
        other = TW.get('magic_fields', f'{invalid}_1')
        self.assertTrue(self.manager.register_manual_field(p, other, args, self.world.now))
        self.assertIsNone(self.manager.register_manual_field(p, field, args, self.world.now))
        self.assertTrue(self.manager.register_manual_field(p, field, args, self.world.now))
        self.assertFalse(await self.rpc(p, 'mf_trigger_hit_by_skill', [323]))
        self.assertFalse(root(p, 'skill_runtime_data')['skill2mf'])
        p.combat.stop(p, self.world.now)
        self.world.now += cast.row['common_cd'] + TW.get('operation_config', 1)['skill_common_cd_time'] + .001
        attack = await self.begin(p, mob, 301, sequence=cast.tid + 2)
        d = [pid(p), 301, b'301_1_30101', list(p.actor.body.position), attack.yaw, [[mob.entity.wire_id]], []]
        self.assertTrue(await self.rpc(p, 'combat_avatar_hit', d))
        await self.tick(p)
        self.assertEqual(len(root(p, 'skill_runtime_data')['skill2mf'][323]['ids']), 1)
        return p, peer, second, mob

    async def test_cooperative_harm_requires_actual_cast_and_hit_then_only_one_target(self):
        p, peer, _, mob = await self.cooperative_field(301)
        self.assertFalse(await self.rpc(peer, 'mf_trigger_hit_by_skill', [323]))
        self.assertFalse(await self.rpc(p, 'mf_trigger_hit_by_skill', [323, 323]))
        self.assertFalse(await self.rpc(p, 'mf_trigger_hit_by_skill', [320]))
        other = self.boss(self.rooms.instance_for_player(p), -1)
        other.body.position = mob.body.position
        p.view.members[other.guid] = SimpleNamespace(actor=other)
        other.body.attrs['HP'] = other.body.attrs['HP_MAX'] // 2
        hp, second = mob.body.attrs['HP'], other.body.attrs['HP']
        self.assertTrue(await self.rpc(p, 'mf_trigger_hit_by_skill', [323]))
        self.assertEqual(hp, mob.body.attrs['HP'])
        self.assertLess(other.body.attrs['HP'], second)
        self.assertFalse(await self.rpc(p, 'mf_trigger_hit_by_skill', [323]))
        self.assertFalse(root(p, 'skill_runtime_data')['skill2mf'])

    async def test_cooperative_heal_uses_lowest_percentage_and_excludes_owner(self):
        p, peer, second, mob = await self.cooperative_field(302)
        self.nearby(p, peer, second)
        for number, player in enumerate((p, peer, second), 1):
            player.actor.body.position = mob.body.position
            await self.edit(player, lambda state: state['attr'].update(HP=state['attr']['HP_MAX'] * number // 4))
        initial = [root(player, 'attr')['HP'] for player in (p, peer, second)]
        self.assertTrue(await self.rpc(p, 'mf_trigger_hit_by_skill', [323]))
        self.assertEqual(initial[0], root(p, 'attr')['HP'])
        self.assertGreater(root(peer, 'attr')['HP'], initial[1])
        self.assertEqual(initial[2], root(second, 'attr')['HP'])
        self.assertFalse(await self.rpc(p, 'mf_trigger_hit_by_skill', [323]))

    async def test_no_phantom_entities_or_buff_ids_after_disconnect(self):
        p, peer, mob, zone, uid = await self.cast_field(3, 320, 320001)
        old = p
        p = await self.relogin(p)
        self.assertFalse(await self.rpc(old, 'mf_collide', uid, uid, list(zone.center), b'create_0'))
        self.assertFalse(await self.rpc(p, 'mf_collide', uid, uid, list(zone.center), b'create_0'))
        self.assertFalse(self.manager.field_candidates(p))
        self.assertFalse(root(p, 'skill_runtime_data')['skill2mf'])

    async def test_real_buff_owned_collision_pair_uses_server_overlap_and_disables_both(self):
        p, peer = await self.roster()
        inst = self.instance((p, peer), 2040)
        self.nearby(p, peer)
        for player in (p, peer):
            service.battle_effects.apply(player.combat.effects, TW, 31282, self.world.now,
                                         inst.spaceno, battle=True)
            self.manager.field_candidates(player)
        first, = self.manager.fields.by_owner[pid(p)]
        second, = self.manager.fields.by_owner[pid(peer)]
        row = TW.get('magic_fields', '11350_1')
        self.assertEqual(row['trigger_mf_id'], (row['no'],))
        self.assertEqual(len(self.manager.field_candidates(p)), 2)
        args = (first, second, list(inst.entrance), b'create_0')
        self.assertFalse(await self.rpc(p, 'mf_collide', *args))
        self.world.now += row['triggerarea_delay']
        self.assertFalse(await self.rpc(peer, 'mf_collide', *args))
        peer.actor.body.position = self.boss(inst).body.position
        self.assertFalse(await self.rpc(p, 'mf_collide', *args))
        peer.actor.body.position = inst.entrance
        self.assertTrue(await self.rpc(p, 'mf_collide', *args))
        self.assertFalse(await self.rpc(p, 'mf_collide', *args))
        self.assertFalse(self.manager.field_candidates(p))
        self.assertFalse(self.manager.field_candidates(peer))
        self.assertFalse(inst.killed_bosses)
