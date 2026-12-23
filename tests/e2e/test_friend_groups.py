"""TW FriendService custom groups over loopback with disposable accounts."""
from dataclasses import replace

from generated import common_pb2 as pb
from hjyy.app import Server
from hjyy.protocol.rpc_index import calculate_rpc_index
from tests.simulator.protocol import read_area_fields, read_prop
from .world_case import WorldCase


class FriendGroups(WorldCase):
    share = False
    users = 3

    def setUp(self):
        super().setUp()
        self.config = replace(self.config, catalog_items=True)
        self.host = self.config.server_id

    async def fields(self, client):
        update = await client.expect(10, pb.AoiProp)
        self.assertEqual(update.guid, client.entity.guid)
        return read_area_fields(update.props)

    async def event(self, client, kind, status=1):
        message = await client.expect(11, pb.AreaMessage)
        self.assertEqual((message.id, message.guid), (client.entity.id, client.entity.guid))
        self.assertEqual(message.method.index,
                         self.server.rpc_catalog.get('friend_do_event').index)
        event, = read_prop(message.param)
        self.assertEqual((event['event'], event['errcode']), (kind, status))
        return event['data']

    async def load(self, client, number=1):
        player = await self.enter(client, number)
        await client.call('loading_completed', {})
        return player

    async def qualify(self, client):
        level = self.world.tw.get('friends', 1)['add_friend_level']
        await self.admin.execute(f'@lv {level}', guid=client.entity.guid)
        await self.fields(client)

    async def befriend(self, a, b):
        aid, bid = a.entity.id, b.entity.id
        await a.call(calculate_rpc_index('friend_send_friend_request'), bid, self.host)
        self.assertEqual((await self.event(a, 3))['pid'], bid)
        requests = (await self.fields(b))['friends']['friend_requests']
        self.assertEqual([row[0] for row in requests], [aid])
        self.assertEqual(await self.event(b, 28),
                         dict(pid=aid, nickname=requests[0][1]))
        await b.call(calculate_rpc_index('friend_add_friend'), aid)
        self.assertEqual((await self.fields(b))['friends']['friend_requests'], [])
        self.assertEqual((await self.event(b, 4))['id'], aid)
        self.assertEqual(await self.event(b, 26), dict(pid=aid))
        self.assertEqual((await self.event(a, 5))['id'], bid)

    async def ok(self, client, name, kind, *args):
        await client.call(calculate_rpc_index(name), *args)
        update = await self.fields(client)
        return update['friends'], await self.event(client, kind)

    async def fail(self, client, name, kind, status, *args):
        await client.call(calculate_rpc_index(name), *args)
        return await self.event(client, kind, status)

    async def test_group_operations_refresh_order_errors_and_privacy(self):
        await self.start()
        async with self.client() as a, self.client() as b, self.client() as c:
            await self.pair(a, b)
            await self.enter(c, 3)
            aid, bid, cid = a.entity.id, b.entity.id, c.entity.id
            self.assertEqual(a.properties['friends']['groups'], [])
            self.assertEqual(a.properties['friends']['group_order_list'], [])
            await self.qualify(a)
            await self.befriend(a, b)
            await self.befriend(a, c)

            friends, data = await self.ok(a, 'friend_add_group', 13, '同学'.encode())
            self.assertEqual(data, {'name': '同学'.encode(), 'group_id': 1})
            self.assertEqual(friends['groups'],
                             [dict(group_id=1, name='同学'.encode(), members=[])])
            self.assertEqual(friends['group_order_list'], [1])
            friends, data = await self.ok(a, 'friend_add_group', 13, '队友'.encode())
            self.assertEqual(data, {'name': '队友'.encode(), 'group_id': 2})
            self.assertEqual(friends['group_order_list'], [1, 2])

            self.assertEqual(
                await self.fail(a, 'friend_add_group', 13, 12, '同学'.encode()), {})
            self.assertEqual(await self.fail(a, 'friend_add_group', 13, 20, b'   '), {})
            self.assertEqual(
                await self.fail(a, 'friend_add_group', 13, 20, '名'.encode() * 25), {})
            self.assertEqual(await self.fail(a, 'friend_add_group', 13, 16, b'\xff'), {})

            friends, data = await self.ok(a, 'friend_enter_group', 15, [bid, cid], 0)
            self.assertEqual(data, {'group_idx': 0})
            self.assertEqual(friends['groups'][0]['name'], '同学'.encode())
            self.assertEqual(set(friends['groups'][0]['members']), {bid, cid})
            self.assertEqual(await self.fail(a, 'friend_enter_group', 15, 13, [bid], 2), {})
            self.assertEqual(await self.fail(a, 'friend_enter_group', 15, 13, [bid], -1), {})
            self.assertEqual(await self.fail(a, 'friend_enter_group', 15, 13, [bid], b'0'), {})
            self.assertEqual(await self.fail(a, 'friend_enter_group', 15, 16, [], 0), {})
            self.assertEqual(await self.fail(a, 'friend_enter_group', 15, 16, [b'bad'], 0), {})
            self.assertEqual(await self.fail(a, 'friend_enter_group', 15, 7, [aid], 0), {})
            self.assertEqual(await self.fail(a, 'friend_enter_group', 15, 15, [bid, cid], 0), {})

            friends, _ = await self.ok(a, 'friend_exit_group', 16, bid, 0)
            self.assertEqual(friends['groups'][0]['members'], [cid])
            self.assertEqual(await self.fail(a, 'friend_exit_group', 16, 13, bid, 2), {})
            self.assertEqual(await self.fail(a, 'friend_exit_group', 16, 16, b'bad', 0), {})
            self.assertEqual(await self.fail(a, 'friend_exit_group', 16, 7, aid, 0), {})
            friends, _ = await self.ok(a, 'friend_exit_group', 16, bid, 0)
            self.assertEqual(friends['groups'][0]['members'], [cid])
            friends, _ = await self.ok(a, 'friend_enter_group', 15, [bid, cid], 0)
            self.assertEqual(set(friends['groups'][0]['members']), {bid, cid})

            friends, data = await self.ok(a, 'friend_edit_group', 34, [cid], [bid], 0)
            self.assertEqual(data, {'group_idx': 0})
            self.assertEqual(friends['groups'][0]['members'], [bid])
            self.assertEqual(await self.fail(a, 'friend_edit_group', 34, 13, [bid], [], 2), {})
            self.assertEqual(await self.fail(a, 'friend_edit_group', 34, 16, b'bad', [], 0), {})
            self.assertEqual(await self.fail(a, 'friend_edit_group', 34, 16, [], b'bad', 0), {})
            self.assertEqual(await self.fail(a, 'friend_edit_group', 34, 16, [b'bad'], [], 0), {})
            self.assertEqual(await self.fail(a, 'friend_edit_group', 34, 16, [], [b'bad'], 0), {})
            self.assertEqual(await self.fail(a, 'friend_edit_group', 34, 7, [bid], [aid], 0), {})
            friends, _ = await self.ok(a, 'friend_edit_group', 34, [], [cid], 0)
            self.assertEqual(set(friends['groups'][0]['members']), {bid, cid})

            friends, data = await self.ok(
                a, 'friend_change_group_name', 29, '同学'.encode(), '同窗'.encode())
            self.assertEqual(data, {'old_name': '同学'.encode(), 'new_name': '同窗'.encode()})
            self.assertEqual(friends['groups'][0]['name'], '同窗'.encode())
            self.assertEqual(set(friends['groups'][0]['members']), {bid, cid})
            self.assertEqual(await self.fail(
                a, 'friend_change_group_name', 29, 13, '旧'.encode(), '新'.encode()), {})
            self.assertEqual(await self.fail(
                a, 'friend_change_group_name', 29, 20, '同窗'.encode(), b''), {})
            self.assertEqual(await self.fail(
                a, 'friend_change_group_name', 29, 20, '同窗'.encode(), b'x' * 25), {})
            self.assertEqual(await self.fail(
                a, 'friend_change_group_name', 29, 12, '同窗'.encode(), '队友'.encode()), {})
            self.assertEqual(await self.fail(
                a, 'friend_change_group_name', 29, 16, b'\xff', '新'.encode()), {})
            self.assertEqual(await self.fail(
                a, 'friend_change_group_name', 29, 16, '同窗'.encode(), b'\xff'), {})
            friends, _ = await self.ok(
                a, 'friend_change_group_name', 29, '同窗'.encode(), '同窗'.encode())
            self.assertEqual(set(friends['groups'][0]['members']), {bid, cid})

            friends, data = await self.ok(a, 'friend_change_groups_pos', 30, [2, 1])
            self.assertEqual(data, {'order_list': [2, 1]})
            self.assertEqual(friends['group_order_list'], [2, 1])
            self.assertEqual([(g['group_id'], g['name']) for g in friends['groups']],
                             [(1, '同窗'.encode()), (2, '队友'.encode())])
            for bad in ([1, 1], [1], [1, 2, 3], [1, b'2'], b'bad'):
                self.assertEqual(
                    await self.fail(a, 'friend_change_groups_pos', 30, 16, bad), {})
            friends, data = await self.ok(a, 'friend_add_group', 13, '帮派'.encode())
            self.assertEqual(data, {'name': '帮派'.encode(), 'group_id': 3})
            self.assertEqual(friends['group_order_list'], [2, 1, 3])
            friends, data = await self.ok(a, 'friend_remove_group', 14, '同窗'.encode())
            self.assertEqual(data, {'name': '同窗'.encode()})
            self.assertEqual([(g['group_id'], g['name'], g['members'])
                              for g in friends['groups']],
                             [(2, '队友'.encode(), []), (3, '帮派'.encode(), [])])
            self.assertEqual(friends['group_order_list'], [2, 3])
            self.assertEqual(
                await self.fail(a, 'friend_remove_group', 14, 13, '同窗'.encode()), {})
            self.assertEqual(await self.fail(a, 'friend_remove_group', 14, 16, b'\xff'), {})

            await b.time_sync()  # Group writes reach only the owner.
            await c.time_sync()
        await self.wait_empty()

    async def test_groups_persist_restart_and_filter_removed_friend(self):
        order = [2, b'all_friends', 1, b'special_following', b'special_followers', b'team_history']
        async with Server(self.config) as server:
            self.attach(server)
            async with self.client() as a, self.client() as b:
                await self.enter(a)
                await self.enter(b, 2)
                bid = b.entity.id
                await self.qualify(a)
                await self.befriend(a, b)
                await self.ok(a, 'friend_add_group', 13, '固定组'.encode())
                await self.ok(a, 'friend_add_group', 13, '第二组'.encode())
                await self.ok(a, 'friend_enter_group', 15, [bid], 0)
                await self.ok(a, 'friend_change_groups_pos', 30, order)
            await self.wait_empty()
        async with Server(self.config) as server:
            self.attach(server)
            async with self.client() as a:
                await self.load(a)
                self.assertEqual(
                    [(g['group_id'], g['name'], g['members'])
                     for g in a.properties['friends']['groups']],
                    [(1, '固定组'.encode(), [bid]), (2, '第二组'.encode(), [])])
                self.assertEqual(a.properties['friends']['group_order_list'], order)
                initial = await self.event(a, 12)
                self.assertEqual((initial[bid.decode()]['id'],
                                  initial[bid.decode()]['online']), (bid, 0))
                await a.call(calculate_rpc_index('friend_remove_friend'), bid)
                self.assertEqual(await self.event(a, 6), dict(id=bid))
                friends, data = await self.ok(
                    a, 'friend_change_group_name', 29, '第二组'.encode(), '新组'.encode())
                self.assertEqual(data, {'old_name': '第二组'.encode(), 'new_name': '新组'.encode()})
                self.assertEqual(
                    [(g['group_id'], g['name'], g['members'])
                     for g in friends['groups']],
                    [(1, '固定组'.encode(), []), (2, '新组'.encode(), [])])
                self.assertEqual(friends['group_order_list'], order)
            await self.wait_empty()
