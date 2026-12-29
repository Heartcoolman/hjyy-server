"""Loopback only. TW 63.1.1.79 request/reply, owner state and fresh SQLite."""
from uuid import uuid4

from hjyy.services import bag_disposal, item_routing, level_cap
from hjyy.services.task_items import NORMAL_BAG, item_entries
from hjyy.sync import b1_bag_daily as fields
from tests.integration.lv129_support import Loopback
from tests.integration.preflight_realm import project

BACK = 'rpc_stuff_operation_back'


class Wave1D(Loopback):
    async def test_all_seven_persistent_special_tabs_compact_over_rpc_and_restart(self):
        peer, player = await self.new_peer(0, level=109)
        cases = {341: 341001, 375: 375001, 384: 384001, 3103: 301192,
                 3113: 3113001, 3158: 3158900, 3171: 3171001}
        roots = {kind: item_routing.destination(self.tw, no) for kind, no in cases.items()}
        self.assertEqual(len(set(roots.values())), 7)
        def stage(state):
            for kind, no in cases.items():
                catalog = self.world.normal_items
                amount = min(3, catalog.limits(no)[0])
                catalog.grant(state, no, amount)
                catalog.grant(state, no, 1, bind=1)
                bag = state[roots[kind]]
                bag[uuid4().hex[:24]] = dict(No=no, index=7, wrap_count=1)
                bag[uuid4().hex[:24]] = dict(No=no, index=10, wrap_count=1, stuff_add_ts=1)
        await self.edit(player, stage)
        expected = {}
        for kind, no in cases.items():
            root = roots[kind]
            with self.subTest(tab=kind):
                self.assertEqual(await self.rpc(peer, 'rpc_clear_up_stuff', kind, back=BACK),
                                 [6, 0, {'stuff_type': kind}])
                bag = expected[root] = self.snapshot(player)[root]
                ordered = sorted((v['index'], v['wrap_count'], v.get('bind', 0),
                                  v.get('stuff_add_ts')) for _, v in item_entries(bag))
                self.assertEqual(ordered, ([(1, 1, 0, None), (2, 1, 1, None), (3, 1, 0, None),
                                            (4, 1, 0, 1)] if kind == 375 else
                                           [(1, 4, 0, None), (2, 1, 1, None), (3, 1, 0, 1)]))
        await self.restart()
        peer, player = await self.resume(0)
        restored = self.snapshot(player)
        self.assertFalse(project(player, True).keys() & expected.keys())
        for root, bag in expected.items():
            with self.subTest(root=root):
                self.assertEqual(restored[root], bag)
                for key, stack in item_entries(bag):
                    wire = peer.props[root][key]
                    self.assertEqual((wire['No'], wire['index'], wire['wc']),
                                     (stack['No'], stack['index'] - 1, stack['wrap_count']))

    async def test_recycle_real_box_merge_single_batch_toggle_and_relogin(self):
        peer, player = await self.new_peer(0, level=109)
        toggle = 'rpc_auto_recycle_stuff'
        async def switch(on):
            self.assertEqual(await self.rpc(peer, toggle, '2_2_5', on, back=toggle + '_back'),
                             [0, {'stuff_type': b'2_2_5'}])
        await self.edit(player, lambda s: self.world.normal_items.grant(s, 304001, 2, bind=1))
        await self.grant(player, 304001)
        initial = self.base(player).get('gold', 0)
        await switch(True)
        key = await self.grant(player, 503067)
        self.assertEqual(await self.rpc(peer, 'rpc_use_stuff', key, back=BACK), [1, 0, {'No': 503067}])
        self.assertNotEqual((await self.rpc(peer, 'rpc_use_stuff', key, back=BACK))[1], 0)
        keys = [await self.grant(player, n) for n in (503068, 503069)]
        self.assertEqual(await self.rpc(peer, 'rpc_use_multi_stuffs', keys, [1, 1], back=BACK),
                         [1, 0, {'No': 503068}])
        await self.restart()
        peer, player = await self.resume(0)
        self.assertEqual(self.base(player)['gold'] - initial, (5 + 10 + 15) * 1000)
        self.assertEqual(peer.props[NORMAL_BAG]['auto_recycle_stuffs'], {'2_2_5': 1})
        def counts():
            return bag_disposal.stack_totals(self.snapshot(player)[NORMAL_BAG])
        self.assertEqual((counts()[304001, 1], counts()[304001, 0]), (2, 1))
        await switch(False)
        key = await self.grant(player, 503067)
        self.assertEqual((await self.rpc(peer, 'rpc_use_stuff', key, back=BACK))[1], 0)
        peer, player = await self.reconnect(peer, player)
        self.assertEqual(self.base(player)['gold'] - initial, 30000)
        self.assertEqual((counts()[304001, 1], counts()[304001, 0]), (7, 1))
        self.assertFalse(self.snapshot(player)[fields.LOCAL]['recycle'])

    async def test_money_range_and_experience_boxes_rejected_rewards_and_seal(self):
        peer, player = await self.new_peer(0, level=109)
        old = self.base(player)
        async def open_one(no, count=1):
            key = await self.grant(player, no, count)
            if count == 1:
                return await self.rpc(peer, 'rpc_use_stuff', key, back=BACK)
            return await self.rpc(peer, 'rpc_use_stuff_multi', key, count, back=BACK)
        for no, count in ((500504, 1), (500724, 2), (500725, 1), (505377, 1)):
            self.assertEqual(await open_one(no, count), [1, 0, {'No': no}])
        self.assertEqual(self.base(player)['exp'] - old['exp'], 10000 + 20000 + 1000 + 880000)
        for no, low, high in ((504003, 1000, 1500), (504007, 3000, 4000)):
            gold = self.base(player).get('gold', 0)
            self.assertEqual(await open_one(no), [1, 0, {'No': no}])
            self.assertTrue(low <= self.base(player)['gold'] - gold <= high)
        for no in (504010, 503031, 501062):
            before = self.base(player)
            self.assertEqual(await open_one(no), [1, 105097, {'No': no}])
            self.assertEqual(self.item_count(player, no), 1)
            self.assertEqual(self.base(player), before)
        await self.restart()
        peer, player = await self.resume(0)
        self.assertEqual(self.snapshot(player)[fields.LOCAL]['events']['today_richang_exp'], 10000)
        for no in (504010, 503031, 501062):
            self.assertEqual(self.item_count(player, no), 1)
        ceiling = level_cap.exp_ceiling(self.tw, 129)
        await self.edit(player, lambda s: s['base'].update(level=129, exp=ceiling - 1))
        self.assertEqual(await open_one(500724), [1, 0, {'No': 500724}])
        self.assertEqual((self.base(player)['level'], self.base(player)['exp']), (129, ceiling))
