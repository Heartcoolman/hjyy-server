"""One settlement per accepted frame, also across a lost owner reply."""
from dataclasses import replace
from unittest.mock import patch

from generated import common_pb2 as pb
from hjyy.app import Server
from hjyy.gateway.dispatcher import dispatch
from hjyy.services import chamber, shop, trades
from hjyy.services.console import Console
from hjyy.services.task_items import NORMAL_BAG, item_entries
from tests.simulator.protocol import apply_area_updates, read_prop
from .world_case import WorldCase


class Settlement(WorldCase):
    def setUp(self):
        super().setUp()
        self.config = replace(self.config, catalog_items=True)

    async def delta(self, client):
        while True:
            kind, msg = await client.receive({10: pb.AoiProp, 11: pb.AreaMessage})
            if kind == 10:
                return apply_area_updates(client.properties, msg.props)
            self.assertEqual(msg.method.index, 1921597561)

    async def reply(self, client, name, *expected):
        want = self.server.rpc_catalog.get(name).index
        while True:
            msg = await client.expect(11, pb.AreaMessage)
            if msg.method.index == 1921597561 and want != 1921597561:
                continue
            self.assertEqual(msg.method.index, want)
            self.assertEqual(read_prop(msg.param), list(expected))
            return

    async def pay(self, a, player, amount):
        self.admin.test_balances = True
        await self.admin.execute(f'@fixture gold {amount}', guid=player.actor.guid)
        await self.delta(a)

    async def test_dispatch_twice_but_allow_identical_new_purchases(self):
        await self.start()
        frames = []

        async def repeat(session, method, payload):
            await dispatch(session, method, payload)
            if session.rpc_shape.get('rpc_name') in trades.OPERATIONS:
                frames.append(session.frame_number)
                await dispatch(session, method, payload)

        async with self.client() as a, self.client() as b:
            player, _ = await self.pair(a, b)
            price = self.world.tw.get('npcshop_items', 644)['price']
            await self.pay(a, player, 5000 + price)
            props = player.actor.properties
            revision = props.revision
            buy = self.server.rpc_catalog.get('npcshop_buy').index
            sell = self.server.rpc_catalog.get('rpc_sell_stuff').index
            with patch('hjyy.gateway.session.dispatch', repeat):
                await a.call(115237396, 316001, 1, 352)
                await self.reply(a, 'chamber_event', b'buy', chamber.PRICE, dict(No=316001))
                for count in (1, 2):
                    await a.call(115237396, 316001, 1, 440)
                    state = await self.delta(a)
                    self.assertEqual(state['base']['gold'], 5000 + price - count * 440)
                    await self.reply(a, 'chamber_event', b'buy', 0,
                                     dict(No=316001, count=1, already_buy=count))
                await a.call(1940148432, [dict(No=316001, count=1, price=440)])
                self.assertEqual((await self.delta(a))[chamber.BOOK]['316001']['buy_count_day'], 3)
                await self.reply(a, 'chamber_event', b'batch_buy', 0, {})
                await a.call(723461240, 316001, 1, 440)
                await self.delta(a)
                await self.reply(a, 'chamber_event', b'sell', 0, dict(No=316001, gold=352))
                await a.call(buy, 644, 1)
                bag = (await self.delta(a))[NORMAL_BAG]
                book = next(v for _, v in item_entries(bag) if v['No'] == 820801)
                await self.reply(a, 'rpc_npcshop', b'buy', shop.OK, dict(errcode=shop.OK))
                await a.call(sell, book['ID'], 1)
                state = await self.delta(a)
                await self.reply(a, 'rpc_stuff_operation_back', 5, shop.OK, {})
                await a.time_sync()
                await b.time_sync()
            self.assertEqual(len(set(frames)), 7)
            self.assertEqual(props.revision, revision + 6)
            self.assertEqual(state['base']['gold'], 5000 - 3 * 440 + 352 + 1)
            self.assertEqual([(v['No'], v['wc']) for _, v in item_entries(state[NORMAL_BAG])],
                             [(316001, 2)])
            self.assertFalse(await self.server.db.pending(props.entity_id))
            self.assertEqual(b.properties[chamber.BOOK], {})

    async def test_terminal_probe_applies_only_to_next_success_in_selected_session(self):
        await self.start()
        lab = Console(self.world, test_settlement=True)
        async with self.client() as a, self.client() as b:
            player, second = await self.pair(a, b)
            key = player.actor.guid
            await self.pay(a, player, 880)
            with self.assertRaises(ValueError):
                await self.admin.execute('@trade repeat', guid=key)
            await lab.execute('@trade lost', guid=key)
            with self.assertRaises(ValueError):
                await lab.execute('@trade repeat', guid=key)
            await lab.execute('@trade cancel', guid=key)
            await lab.execute('@trade repeat', guid=key)
            self.assertIsNone(second.session.trade_probe)
            await a.call(115237396, 316001, 1, 352)
            await self.reply(a, 'chamber_event', b'buy', chamber.PRICE, dict(No=316001))
            self.assertEqual(player.session.trade_probe, 'repeat')
            revision = player.actor.properties.revision
            with patch.object(self.server.db, 'commit_properties', wraps=self.server.db.commit_properties) as commit:
                await a.call(115237396, 316001, 1, 440)
                self.assertEqual((await self.delta(a))['base']['gold'], 440)
                await self.reply(a, 'chamber_event', b'buy', 0, dict(No=316001, count=1, already_buy=1))
                await a.time_sync()
                first, retry = commit.await_args_list
                self.assertEqual(first.args[1], retry.args[1])
            self.assertIsNone(player.session.trade_probe)
            self.assertEqual(player.actor.properties.revision, revision + 1)
            await b.time_sync()

    async def test_restart_after_commit_before_reply_confirms_only_covered_owner_trades(self):
        async with Server(self.config) as server:
            self.attach(server)
            async with self.client() as a:
                player = await self.enter(a)
                await self.pay(a, player, 880)
                props = player.actor.properties
                other = await self.world.change(player.actor.guid, 'unrelated', lambda _: b'finished')
                await Console(self.world, test_settlement=True).execute('@trade lost')
                await a.call(115237396, 316001, 1, 440)
                await self.expect_closed(a)
            await self.wait_empty()
            unrelated, receipt = await server.db.pending(props.entity_id)
            self.assertEqual(unrelated, other)
            self.assertEqual(receipt.result, b'chamber_buy')
            self.assertEqual(receipt.revision, other.revision + 1)
        async with Server(self.config) as server:
            self.attach(server)
            async with self.client() as b:
                await self.enter(b, 2)
                await b.time_sync()
                self.assertEqual(await server.db.pending(props.entity_id), [other, receipt])
            await self.wait_empty()
            async with self.client() as a:
                await self.enter(a)
                await a.time_sync()
                self.assertEqual(a.properties['base']['gold'], 440)
                self.assertEqual(a.properties[chamber.BOOK]['316001']['buy_count_day'], 1)
                self.assertEqual(await server.db.pending(props.entity_id), [other])
                await a.call(115237396, 316001, 1, 440)
                self.assertEqual((await self.delta(a))['base']['gold'], 0)
                await self.reply(a, 'chamber_event', b'buy', 0, dict(No=316001, count=1, already_buy=2))
