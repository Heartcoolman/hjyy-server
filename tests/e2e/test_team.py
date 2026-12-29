"""Local TW team wire exchanges. Event numbers are from common/consts/team."""
from dataclasses import replace

from generated import common_pb2 as pb
from hjyy.sync.schema import View
from tests.simulator.peer import public_fields
from tests.simulator.protocol import apply_area_updates, read_prop
from .world_case import WorldCase, transfer_for_test


class Team(WorldCase):
    users = 3
    share = False

    def setUp(self):
        super().setUp()
        self.config = replace(self.config, catalog_items=True)

    async def call(self, client, name, *args):
        await client.call(self.server.rpc_catalog.get(name).index, *args)

    async def packet(self, c, name='team_event'):
        frame = await c.expect(11, pb.AreaMessage)
        self.assertEqual((frame.id, frame.guid), (c.entity.id, c.entity.guid))
        self.assertEqual(frame.method.index, self.server.rpc_catalog.get(name).index)
        return read_prop(frame.param)

    async def event(self, c, code, expected=1):
        number, err, data = await self.packet(c)
        self.assertEqual((number, err), (code, expected))
        return data

    async def update(self, c):
        msg = await c.expect(10, pb.AoiProp)
        self.assertEqual(msg.guid, c.entity.guid)
        return apply_area_updates(c.properties, msg.props)['team']

    async def create(self, c):
        self.assertEqual(c.properties['team']['is_ready'], 1)
        await self.call(c, 'team_create', 5)
        team = await self.update(c)
        tid = team['team_id']
        self.assertTrue(tid)
        self.assertEqual(team['leader_id'], c.entity.id)
        self.assertEqual(team['members'], [c.entity.id] + [b''] * 4)
        self.assertEqual(team['base']['target'], 0)
        self.assertEqual((await self.event(c, 6))['tid'], tid)
        return tid

    async def invite(self, a, b):
        await self.call(a, 'team_invite', b.entity.id, self.config.server_id)
        self.assertEqual((await self.event(a, 1001))['to_pid'], b.entity.id)
        request = (await self.event(b, 3001))['invite']
        self.assertEqual(request['pid'], a.entity.id)
        self.assertEqual(request['nickname'], a.properties['base']['nickname'])
        self.assertEqual(request['target'], a.properties['team']['base']['target'])

    async def accept(self, a, b):
        await self.call(b, 'team_deal_invite', a.entity.id, '0', {})
        self.assertEqual((await self.event(b, 1003))['opt'], b'0')
        self.assertEqual(await self.event(a, 3003),
                         dict(pid=b.entity.id, opt=b'0', nickname=b.properties['base']['nickname']))
        team = await self.update(b)
        self.assertEqual(await self.update(a), team)
        await self.event(b, 12)
        self.assertEqual((await self.event(a, 2012))['pid'], b.entity.id)
        return team

    async def test_recommended_invites_owner_positions_transfer_and_last_exit(self):
        await self.start()
        async with self.client() as a, self.client() as b:
            leader, member = await self.pair(a, b)
            aid, bid = a.entity.id, b.entity.id
            tid = await self.create(a)
            low, high = self.world.tw.get('team_data', 1)['join_team_level']
            await self.call(a, 'team_find_recommend_players', 0, low, high)
            recommendation, = (await self.event(a, 22))['players']
            self.assertEqual(recommendation['pid'], bid)
            self.assertEqual(recommendation['server_hostnum'], self.config.server_id)
            self.assertNotIn('space_id', recommendation)
            self.assertNotIn('XIUWEI', recommendation)
            await self.invite(a, b)
            await self.call(b, 'team_deal_invite', aid, '1', {})
            await self.event(b, 1003)
            self.assertEqual(await self.event(a, 3003),
                             dict(pid=bid, opt=b'1', nickname=b.properties['base']['nickname']))
            await self.call(b, 'team_deal_invite', aid, '0', {})
            await self.event(b, 1003, 1002)
            self.assertFalse(b.properties['team']['team_id'])
            await self.invite(a, b)
            team = await self.accept(a, b)
            self.assertEqual(team['members'][:2], [aid, bid])
            self.assertEqual(team['players_base'][bid.decode()]['space_no'], member.actor.body.spaceno)
            self.assertEqual(team['players_base'][bid.decode()]['XIUWEI'], b.properties['attr']['XIUWEI'])
            self.assertNotIn('team', member.actor.properties.snapshot(View.STORE))
            self.assertEqual(set(leader.actor.properties.snapshot_root('team', View.OBSERVER)),
                             {'team_id', 'leader_id', 'capacity', 'cs_team_tag', 'cs_team_members'})
            await self.call(a, 'team_pull_member_position')
            pos, = await self.packet(a, 'team_member_update_position')
            self.assertEqual(set(pos), {aid.decode(), bid.decode()})
            x, y, z = b.xyz
            await b.send(b.movement(x + 0.1, y, z))
            changed, = await self.packet(a, 'team_member_update_position')
            self.assertEqual(changed[bid.decode()], list(member.actor.body.position))
            await self.call(b, 'team_change_leader', bid)
            await self.event(b, 5, 7)
            await self.call(a, 'team_change_leader', bid)
            for client in (a, b):
                self.assertEqual((await self.update(client))['leader_id'], bid)
                await self.event(client, 5)
            await self.call(a, 'team_leave')
            self.assertFalse((await self.update(a))['team_id'])
            self.assertEqual((await self.event(a, 10))['tid'], tid)
            self.assertNotIn(aid, (await self.update(b))['members'])
            self.assertEqual((await self.event(b, 2010))['pid'], aid)
            await self.call(b, 'team_leave')
            self.assertFalse((await self.update(b))['players_base'])
            await self.event(b, 10)
            self.assertFalse(self.world.teams.groups)
            await a.time_sync()
            await b.time_sync()

    async def test_find_detail_and_apply_only_current_leader_can_confirm(self):
        await self.start()
        async with self.client() as a, self.client() as b, self.client() as c:
            await self.pair(a, b)
            await self.enter(c, 3)
            tid = await self.create(a)
            await self.call(b, 'team_find_teams', '0')
            summary, = (await self.event(b, 17))['team_list']
            self.assertEqual(summary['tid'], tid)
            self.assertEqual(summary['members']['leader'], a.entity.id)
            self.assertEqual(summary['members']['size'], 1)
            self.assertNotIn('XIUWEI', summary['members']['members'][0])
            await self.call(b, 'rpc_fetch_team_detail', tid, {})
            self.assertEqual(await self.event(b, 49), summary)
            bid = b.entity.id
            await self.call(b, 'team_apply', tid, '0', {})
            await self.event(b, 7)
            applications = (await self.update(a))['apply_data']
            self.assertEqual(applications['ids'], [bid])
            self.assertEqual(applications[bid.decode()]['hostnum'], self.config.server_id)
            self.assertNotIn('XIUWEI', applications[bid.decode()])
            self.assertNotIn('space_id', applications[bid.decode()])
            await self.event(a, 2007)
            await self.call(c, 'team_deal_apply', bid, '0')
            await self.event(c, 8, 2)
            await self.call(b, 'team_apply', tid, '0', {})
            await self.event(b, 7, 1003)
            await self.call(a, 'team_deal_apply', bid, '1')
            self.assertEqual((await self.update(a))['apply_data'], {'ids': []})
            self.assertEqual((await self.event(a, 8))['opt'], b'1')
            await self.call(a, 'team_deal_apply', bid, '0')
            await self.event(a, 8, 6)
            await self.call(b, 'team_apply_teams', [tid], [], '0')
            await self.event(b, 7)
            await self.update(a)
            await self.event(a, 2007)
            await self.call(a, 'team_deal_apply', bid, '0')
            self.assertEqual((await self.event(a, 8))['opt'], b'0')
            self.assertEqual((await self.update(a))['apply_data'], {'ids': []})
            await self.event(a, 2009)
            self.assertEqual((await self.update(b))['team_id'], tid)
            await self.event(b, 9)
            await self.call(b, 'team_kick', a.entity.id)
            await self.event(b, 11, 7)
            await self.call(a, 'team_kick', bid)
            self.assertNotIn(bid, (await self.update(a))['members'])
            await self.event(a, 2011)
            self.assertFalse((await self.update(b))['team_id'])
            self.assertEqual((await self.event(b, 11))['leader_nickname'], a.properties['base']['nickname'])
            await c.time_sync()

    async def test_offline_reconnect_both_members_and_automatic_leader_handover(self):
        await self.start()
        async with self.client() as a:
            await self.enter(a)
            tid = await self.create(a)
            async with self.client() as b:
                await self.enter(b, 2)
                await self.invite(a, b)
                await self.accept(a, b)
                bid = b.entity.id
            self.assertFalse((await self.update(a))['players_base'][bid.decode()]['online'])
            self.assertEqual((await self.event(a, 3))['pid'], bid)
            await self.call(a, 'team_change_leader', bid)
            await self.event(a, 5, 11)
            async with self.client() as again:
                await self.enter(again, 2)
                self.assertEqual(again.entity.id, bid)
                self.assertEqual((await self.update(again))['team_id'], tid)
                await self.event(again, 2)
                self.assertTrue((await self.update(a))['players_base'][bid.decode()]['online'])
                await self.event(a, 2002)
            await self.update(a)
            await self.event(a, 3)
        await self.wait_empty()
        self.assertFalse(self.world.teams.connections)
        async with self.client() as a, self.client() as b:
            await self.enter(a)
            snapshot = await self.update(a)
            await self.event(a, 2)
            self.assertEqual(snapshot['team_id'], tid)
            self.assertFalse(snapshot['players_base'][bid.decode()]['online'])
            await self.enter(b, 2)
            await self.update(b)
            await self.event(b, 2)
            await self.update(a)
            await self.event(a, 2002)
            await self.call(a, 'team_leave')
            await self.update(a)
            await self.event(a, 10)
            new = await self.update(b)
            self.assertEqual(new['leader_id'], bid)
            await self.event(b, 2010)
            await self.event(b, 5)
            await self.call(b, 'team_leave')
            await self.update(b)
            await self.event(b, 10)
            self.assertFalse(self.world.teams.by_member)
        await self.wait_empty()
        async with self.client() as b:
            await self.enter(b, 2)
            self.assertFalse(b.properties['team']['team_id'])
            await b.time_sync()

    async def test_expiry_wrong_host_blacklist_and_unauthorized_operations(self):
        from hjyy.services.chat import roster
        await self.start()
        book = self.world.teams
        now = book.clock()
        book.clock = lambda: now
        async with self.client() as a, self.client() as b, self.client() as other:
            owner, member = await self.pair(a, b)
            await self.enter(other, 3)
            host = self.config.server_id
            aid, bid = a.entity.id, b.entity.id
            await self.call(a, 'team_create', 6)
            await self.event(a, 6, 26)
            tid = await self.create(a)
            before = owner.actor.properties.revision
            for pid, server, error in ((aid, host, 13), (bid, host + 1, 12), ([], host, 12)):
                await self.call(a, 'team_invite', pid, server)
                await self.event(a, 1001, error)
            args = (roster(self.world), member.session.session_id, owner.session.char.id)
            self.world.chat.block(*args)
            await self.call(a, 'team_invite', bid, host)
            await self.event(a, 1001, 21)
            await self.call(b, 'team_find_teams', '0')
            self.assertFalse((await self.event(b, 17))['team_list'])
            self.world.chat.block(*args, False)
            await self.invite(a, b)
            await self.call(a, 'team_invite', bid, host)
            await self.event(a, 1001, 209929)
            await self.call(other, 'team_deal_invite', aid, '0', {})
            await self.event(other, 1003, 1002)
            for op, extra in (('2', {}), ('0', {'is_cs_team': 1}), ([], {})):
                await self.call(b, 'team_deal_invite', aid, op, extra)
                await self.event(b, 1003, 12)
            now += self.world.tw.get('team_data', 1)['invite_time']
            book.expire(now)
            await self.call(b, 'team_deal_invite', aid, '0', {})
            await self.event(b, 1003, 1002)
            self.assertEqual(owner.actor.properties.revision, before)
            self.assertNotIn(bid, book.by_member)
            await self.call(b, 'team_apply', tid, '0', {})
            await self.event(b, 7)
            await self.update(a)
            await self.event(a, 2007)
            now += self.world.tw.get('team_data', 1)['apply_time']
            self.assertEqual((await self.update(a))['apply_data']['ids'], [])
            await self.event(a, 43)
            await self.call(a, 'team_deal_apply', bid, '0')
            await self.event(a, 8, 6)
            self.assertFalse(book.groups[tid].applications)
            self.assertEqual(book.groups[tid].slots, [aid] + [b''] * 4)
            await b.time_sync()

    async def test_target_and_group_slot_validation(self):
        await self.start()
        async with self.client() as a, self.client() as b:
            await self.pair(a, b)
            await self.create(a)
            await self.invite(a, b)
            await self.accept(a, b)
            aid, bid = a.entity.id, b.entity.id
            # 36 links to play_index[59] and 26 is a guild-only target.
            for target, expected in (('36', 9), ('26', 109333)):
                await self.call(a, 'team_set_base_conf', target, False)
                await self.event(a, 13, expected)
            await self.call(a, 'team_set_base_conf', '9', False)
            for client in (a, b):
                self.assertEqual((await self.update(client))['base']['target'], 9)
                await self.event(client, 13)
            await self.call(b, 'team_change_capacity', 10)
            await self.event(b, 39, 7)
            await self.call(a, 'team_set_base_conf', '0', False)
            for client in (a, b):
                await self.update(client)
                await self.event(client, 13)
            await self.call(a, 'team_change_capacity', 10)
            for client in (a, b):
                self.assertEqual(len((await self.update(client))['members']), 10)
                await self.event(client, 39)
            await self.call(a, 'team_change_member_pos', 1, 10)
            await self.event(a, 40, 25)
            await self.call(a, 'team_change_member_pos', 1, 5)
            for client in (a, b):
                self.assertEqual((await self.update(client))['members'][5], bid)
                await self.event(client, 40)
            await self.call(a, 'team_set_member_pos', [aid, aid] + [b''] * 8)
            await self.event(a, 41, 28)
            await self.call(a, 'team_set_member_pos', [aid, bid] + [b''] * 8)
            for client in (a, b):
                self.assertEqual((await self.update(client))['members'][:2], [aid, bid])
                await self.event(client, 41)

    async def test_public_projection_never_carries_member_profiles(self):
        self.config = replace(self.config, share_avatars=True)
        await self.start()
        async with self.client() as a, self.client() as b:
            await self.enter(a)
            tid = await self.create(a)
            await self.enter(b, 2)
            seen = await self.appears(b, a)
            self.assertEqual(seen['team'],
                             dict(team_id=tid, leader_id=a.entity.id, capacity=5, cs_team_tag=0, cs_team_members=0))
            await self.appears(a, b)
            await self.call(a, 'team_leave')
            await self.update(a)
            await self.event(a, 10)
            delta = await b.expect(10, pb.AoiProp)
            self.assertEqual(delta.guid, a.entity.guid)
            self.assertEqual(public_fields(delta.props, initial=False, catalog=True),
                             ['team.leader_id', 'team.team_id'])
            self.assertFalse(apply_area_updates(seen, delta.props)['team']['team_id'])
            await b.time_sync()

    async def test_rejection_leave_and_map_change_stop_teammate_positions(self):
        await self.start()
        async with self.client() as a, self.client() as b:
            _, member = await self.pair(a, b)
            await self.create(a)
            await self.call(a, 'team_pull_member_position')
            pos, = await self.packet(a, 'team_member_update_position')
            self.assertEqual(set(pos), {a.entity.id.decode()})
            await self.invite(a, b)
            await self.call(b, 'team_deal_invite', a.entity.id, '1', {})
            await self.event(b, 1003)
            await self.event(a, 3003)
            x, y, z = b.xyz
            await b.send(b.movement(x + 0.1, y, z))
            await b.time_sync()
            await a.time_sync()
            await self.invite(a, b)
            await self.accept(a, b)
            pos, = await self.packet(a, 'team_member_update_position')
            self.assertIn(b.entity.id.decode(), pos)
            await transfer_for_test(self.world, member, 2104)
            self.assertEqual(await b.transferred(), 2104)
            pos, = await self.packet(a, 'team_member_update_position')
            self.assertNotIn(b.entity.id.decode(), pos)
            await b.send(b.movement(*b.xyz, speed=0, yaw=b.yaw))
            for client in (a, b):
                state = await self.update(client)
                self.assertEqual(state['players_base'][b.entity.id.decode()]['space_no'], 2104)
                await self.event(client, 44)
            await self.call(a, 'team_leave')
            await self.update(a)
            await self.event(a, 10)
            await self.update(b)
            await self.event(b, 2010)
            await self.event(b, 5)
            self.assertFalse(self.world.teams.connections[a.entity.id].watch_positions)
            await a.time_sync()

    async def test_concurrent_approvals_keep_single_membership(self):
        import asyncio
        await self.start()
        async with self.client() as a, self.client() as b, self.client() as c:
            await self.pair(a, b)
            await self.enter(c, 3)
            ta, tb = await self.create(a), await self.create(b)
            await self.call(c, 'team_apply_teams', [ta, tb], [], '0')
            for leader in (a, b):
                await self.event(c, 7)
                await self.update(leader)
                await self.event(leader, 2007)
            await asyncio.gather(*(self.call(leader, 'team_deal_apply', c.entity.id, '0')
                                   for leader in (a, b)))
            joined = await self.update(c)
            await self.event(c, 9)
            winner, loser = (a, b) if joined['team_id'] == ta else (b, a)
            await self.event(winner, 8)
            self.assertIn(c.entity.id, (await self.update(winner))['members'])
            await self.event(winner, 2009)
            rest = await self.update(loser)
            self.assertNotIn(c.entity.id, rest['members'])
            self.assertEqual(rest['apply_data']['ids'], [])
            await self.event(loser, 43)
            await self.event(loser, 8, 6)
            self.assertEqual(sum(c.entity.id in group.profiles for group in self.world.teams.groups.values()), 1)
            await c.time_sync()

    async def test_detach_stops_both_same_scene_position_subscriptions(self):
        import asyncio
        await self.start()
        async with self.client() as a, self.client() as b:
            await self.pair(a, b)
            await self.create(a)
            await self.invite(a, b)
            await self.accept(a, b)
            for c in (a, b):
                await self.call(c, 'team_pull_member_position')
                positions, = await self.packet(c, 'team_member_update_position')
                self.assertEqual(len(positions), 2)
            await self.call(b, 'team_leave')
            await self.update(b)
            await self.event(b, 10)
            await self.update(a)
            await self.event(a, 2010)
            positions, = await self.packet(a, 'team_member_update_position')
            self.assertEqual(set(positions), {a.entity.id.decode()})
            for c in (a, b):
                x, y, z = c.xyz
                await c.send(c.movement(x + 0.1, y, z))
            await asyncio.sleep(self.config.tick_seconds * 3)
            positions, = await self.packet(a, 'team_member_update_position')
            self.assertEqual(set(positions), {a.entity.id.decode()})
            self.assertFalse(self.world.teams.connections[b.entity.id].watch_positions)
            await a.time_sync()
            await b.time_sync()
