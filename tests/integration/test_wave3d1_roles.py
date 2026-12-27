"""TW 63.1.1.79 server-only draft. Loopback TCP peers, temporary SQLite."""
import asyncio
import itertools
import math
import time
from types import SimpleNamespace
from unittest.mock import patch

from hjyy.services import adventure, chapter, fuyuan, item_routing, life_skills as life
from hjyy.services import p9_jianghu_adventure, story_monsters, task_materials
from hjyy.entities import player_avatar
from hjyy.services import xingdang_specials as special, xingshang_yabiao as trade
from hjyy.services.task_items import item_entries
from hjyy.sync.schema import View
from tests.integration.lv129_support import Loopback
from tests.unit.test_wave3d1_tables import with_extra, process


class Roles(Loopback):
    async def team(self, players):
        (peer, role), *members = players
        teams = self.world.teams
        pid = role.session.entity.wire_id
        await peer.call('team_create', 5)
        await peer.wait_for(lambda: pid in teams.by_member, desc='create')
        for other, player in members:
            uid = player.session.entity.wire_id
            await peer.call('team_invite', uid, self.config.server_id)
            await other.wait_for(lambda: (pid, uid) in teams.invitations, desc='invite')
            await other.call('team_deal_invite', pid, '0', {})
            await other.wait_for(lambda: uid in teams.by_member[pid].profiles, desc='invite accepted')

    async def test_trip_needs_live_roster_movement_exchange_and_return(self):
        players = [await self.new_peer(i, level=68) for i in range(3)]
        peer, role = players[0]

        async def travel(stop):
            scene, xyz = trade.stop(self.tw, stop)
            for client, member in players:
                if member.actor.body.spaceno != scene:
                    await self.arrive(client, member, scene, xyz)
                else:
                    # Feed actual ForwardPosInfo frames. Only the local movement
                    # clock is accelerated. Travel.check still validates every step.
                    start = member.actor.body.position
                    limits = member.travel.limits
                    steps = max(1, math.ceil(math.dist(start, xyz) / (0.95 * limits.burst)))
                    moved = member.session.move_count
                    interval = limits.burst / limits.max_speed
                    clock = itertools.count(max(member.travel.updated, time.monotonic()) + interval, interval)
                    with patch.object(player_avatar, 'time', SimpleNamespace(monotonic=clock.__next__)):
                        for i in range(1, steps + 1):
                            position = [a + (b - a) * i / steps for a, b in zip(start, xyz)]
                            await client.raw.send(client.raw.movement(*position))
                        await client.wait_for(lambda: member.session.move_count >= moved + steps,
                                              timeout=10, desc='checked movement')
                    self.assertLess(math.dist(member.actor.body.position, xyz), .001)

        async def call(name, *args, expect=1):
            back = 'xingshang_do_event' if name.startswith('xingshang') else 'yabiao_do_event'
            result, = await self.rpc(peer, name, *args, back=back)
            self.assertEqual(result['errcode'], expect, (name, args, result))
            return result['data']

        await travel(0)
        ticket = self.tw.get('yabiao_mache_normal', 1)['need_goods']
        price = self.tw.get('chamber_items', ticket)['price']

        def setup(data):
            data['base']['gold'] = price
            # Keep a real tracked objective in Jiangnan across the escort restart.
            p9_jianghu_adventure.set_legacy(data, adventure._accepted(int(time.time())))
            chapter._start(data[chapter.TASKS], adventure.FIRST)

        await self.edit(role, setup)
        _, code, _ = await self.rpc(peer, 'chamber_buy', ticket, 1, price, back='chamber_event')
        self.assertEqual((code, self.base(role)['gold'], self.item_count(role, ticket)), (0, 0, 1))
        objective = chapter.target(self.tw, role)
        await call('yabiao_request', expect=trade.ERR_NOT_IN_TEAM)
        await self.team(players)
        await call('yabiao_request')
        visible = trade.scene_candidates(self.world, role, 5)
        self.assertTrue({9012, 9043, 9010} <= {a.template for a in visible.values()})
        cart_id = self.snapshot(role)['yabiao']['run']['mache_id']
        self.assertIn(cart_id, {a.entity.wire_id for a in visible.values()})
        await call('yabiao_change_dest', 1)
        await call('yabiao_arrive_milestone', expect=trade.ERR_MACHE_FAR)
        await call('yabiao_finish_xingshang', expect=trade.ERR_FINISH)
        await travel(1)
        await call('yabiao_arrive_milestone')
        self.assertEqual(self.snapshot(role)['yabiao']['run']['milestone'], 1)
        await call('yabiao_finish_xingshang', expect=trade.ERR_FINISH)
        await call('xingshang_buy_goods', 1, 409505, 10, 1, 1, 0, expect=trade.ERR_PRICE_CHANGED)
        for origin, target in ((1, 8), (8, 9), (9, 12), (12, 13), (13, 8)):
            market = await call('xingshang_get_npc_inventory', origin, 1)
            purchases = market['goods_count']
            for no, count in purchases.items():
                await call('xingshang_buy_goods', origin, no, count, market['buy_price'][no], 1, 0)
            await call('yabiao_change_dest', target)
            if origin == 1:
                await call('yabiao_finish_xingshang', expect=trade.ERR_INVENTORY_NOT_EMPTY)
                await self.restart()
                players = [await self.resume(i) for i in range(3)]
                peer, role = players[0]
                # The loopback server may respawn a character on the default
                # map. Return to the departure merchant, not the destination.
                await travel(origin)
                saved = self.snapshot(role)
                self.assertEqual(saved['xingshang']['goods'], purchases)
                self.assertNotIn(saved['yabiao']['run']['task_id'], saved['tasks_data'])
                chapter._story_view(saved, self.tw)
                chapter.validate_offer(saved, self.tw)
                async with role.lock:
                    await chapter.recover_locked(self.world, role)
                    story_monsters.reconcile(self.world, role)
                    self.assertEqual(chapter.target(self.tw, role), objective)
                owner = role.actor.properties.snapshot(View.OWNER)
                self.assertEqual(owner['tasks_data'][saved['yabiao']['run']['task_id']]['No'], 12011)
                route = owner['team']['task_data']['yabiao_team_data_key']
                self.assertEqual((route['dest_man_id'], route['mache_id']), (8, cart_id))
                self.assertEqual(owner['team']['task_data']['xingshang_count_data'], purchases)
                await call('yabiao_arrive_milestone', expect=trade.ERR_NOT_IN_TEAM)
                await self.team(players)
            await travel(target)
            cart, = trade.candidates(self.world, players[1][1], 5).values()
            self.assertEqual((cart.template, cart.entity.wire_id), (9012, cart_id))
            self.assertEqual(cart.body.position, role.actor.body.position)
            for a, b in zip(cart.body.position, trade.stop(self.tw, target)[1]):
                self.assertAlmostEqual(a, b, places=3)
            await call('yabiao_arrive_milestone')
            await call('yabiao_arrive_milestone', expect=trade.ERR_MACHE_FAR)
            prices = trade.price_rows(self.tw, target)
            for no, count in purchases.items():
                await call('xingshang_sell_goods', target, {no: count}, prices[no]['sale_exp'], 1, 0)
        self.assertEqual(self.base(role)['yinbing'], 200000)
        await call('yabiao_finish_xingshang', expect=trade.ERR_MACHE_FAR)
        await call('yabiao_change_dest', 0)
        await travel(0)
        await call('yabiao_arrive_milestone')
        result = await call('yabiao_finish_xingshang')
        self.assertEqual(result['yinbing'], 200000)
        self.assertIn(506013, result['stuffs'])
        await call('yabiao_finish_xingshang', expect=trade.ERR_NOT_DURING)
        self.assertEqual(self.base(role)['yinbing'], 0)
        self.assertEqual(self.snapshot(role)['yabiao']['reward_count'], 1)
        self.assertEqual(chapter.target(self.tw, role), objective)
        self.assertNotIn(saved['yabiao']['run']['task_id'],
                         role.actor.properties.snapshot_root('tasks_data', View.OWNER))
        self.assertFalse(trade.candidates(self.world, role, 5))

    async def test_divination_distance_accept_restart_and_expiry(self):
        peer, role = await self.new_peer(0)
        scene, position = fuyuan.teller(self.tw, 18010)
        fee = fuyuan.price(self.tw, 0, 0)
        await self.edit(role, lambda d: d['base'].update(gold=fee))
        args = ('fuyuan_divine', 18010, 0)
        self.assertEqual(await self.rpc(peer, *args, back='rpc_fuyuan_divine'), [115006, []])
        await self.arrive(peer, role, scene, position)
        code, [number] = await self.rpc(peer, *args, back='rpc_fuyuan_divine')
        self.assertEqual((code, self.base(role)['gold']), (0, 0))
        self.assertFalse(fuyuan.summary(self.snapshot(role), self.tw, time.time()))
        name = 'fuyuan_divine_accept'
        self.assertEqual(await self.rpc(peer, name, back='rpc_' + name), [0, [number]])
        stamp = time.time()
        before = fuyuan.summary(self.snapshot(role), self.tw, stamp)
        self.assertEqual(before['sign'], number)
        await self.restart()
        peer, role = await self.resume(0)
        self.assertEqual(await self.rpc(peer, name, back='rpc_' + name), [115009, []])
        self.assertEqual(fuyuan.summary(self.snapshot(role), self.tw, stamp), before)
        self.assertEqual(fuyuan.summary(self.snapshot(role), self.tw, before['expires_at']), {})
        await self.edit(role, lambda d: fuyuan.refresh(d, self.tw, before['expires_at']))
        self.assertEqual(self.snapshot(role)['fuyuan_data']['today_divine'], -1)

    async def test_two_accounts_cook_buy_exactly_once_and_restart(self):
        tw = with_extra(self.tw)
        chef, seller = await self.new_peer(0)
        customer, buyer = await self.new_peer(1)
        await self.rpc(chef, 'new_identity_confirm_identity', 1, 0, back='new_identity_do_event')
        dish = 3158242
        price = tw.get('chef_commerce_shop_goods', dish)['price']
        vegetables = tw.get('npcshop_items', 6447)
        await self.edit(seller, lambda d: d['base'].update(gold=vegetables['price'] + 1000))
        _, code, _ = await self.rpc(chef, 'npcshop_buy', vegetables['goods_no'], 1, back='rpc_npcshop')
        self.assertEqual((code, self.item_count(seller, 3158910)), (0, 1))
        await self.edit(buyer, lambda d: d['base'].update(silver=price))
        result = {}
        def make(data):
            code, output = special.cook(data, tw, process(), now=int(time.time()))
            self.assertEqual(code, 0)
            result.update(output)
        await self.edit(seller, make)
        self.assertEqual(result['stuff_no'], dish)
        progression = self.snapshot(seller)['identity']
        self.assertEqual((progression['business_fee_value'][49], progression['skill_fee_value'][50]),
                         (20, 20))
        event, = await self.rpc(chef, 'new_identity_upgrade_level', back='new_identity_do_event')
        self.assertEqual(event['data']['level'], 2)
        event, = await self.rpc(chef, 'new_identity_upgrade_skill', 11, back='new_identity_do_event')
        self.assertEqual(event['error'], 0)

        def sell(data):
            code, listed = special.shop_sell(data, tw, int(time.time()), result['stuff_id'], price, [],
                                             market=True)
            self.assertEqual(code, 0)
            result.update(listed)
        await self.edit(seller, sell)
        offers, = await self.rpc(customer, 'rpc_elite_chef_shop_get_item_by_pid',
                                 seller.session.entity.wire_id, back='rpc_elite_chef_shop_do_event')
        listing = offers['data'][result['sid']]
        self.assertEqual((offers['event'], listing['No'], listing['price']), (7, dish, price))
        initial = self.base(seller)['silver']
        self.assertEqual(self.base(seller)['gold'], 720)
        async def purchase(quote):
            return await special.shop_purchase(buyer.session, seller.session.entity.wire_id,
                                               result['sid'], quote, dish)
        self.assertEqual((await purchase(price - 1))[0], special.ERR_NOT_PARAM)
        self.assertEqual(self.base(buyer)['silver'], price)
        replies = await asyncio.gather(purchase(price), purchase(price))
        self.assertCountEqual([x[0] for x in replies], [0, special.ERR_NOT_ITEM])
        await self.restart()
        _, seller = await self.resume(0)
        _, buyer = await self.resume(1)
        self.assertEqual(self.base(seller)['silver'], initial + 126)
        self.assertEqual(self.base(buyer)['silver'], 0)
        self.assertEqual(self.snapshot(seller)['identity']['business_fee_value'][49], 15)
        self.assertEqual(self.snapshot(seller)['identity']['skill_fee_value'][50], 16)
        self.assertFalse(self.snapshot(seller)[special.SHOP])
        self.assertEqual([v['No'] for _, v in item_entries(self.snapshot(buyer)[special.DISHES])], [dish])

    async def test_harvest_cancel_and_brew_guild_medicine(self):
        peer, role = await self.new_peer(0)
        await self.arrive(peer, role, 5)
        tw = with_extra(self.tw)
        original = self.world.candidates

        def candidates(scene_id=None, *, simulator=None, viewer=None):
            result = original(scene_id, simulator=simulator, viewer=viewer)
            if viewer and scene_id == 5:
                result.update(life.candidates(self.world, viewer, scene_id))
            return result

        async def collect(serial, tool, *, cancel=False):
            actor = next(a for a in life.candidates(self.world, role, 5).values()
                         if a.placement == serial)
            await self.approach(peer, role, actor)
            wire = actor.entity.wire_id
            tool_id = '-1' if tool is None else next(
                k for k, v in item_entries(self.snapshot(role)['identity_stuffs_data']) if v['No'] == tool)
            back = 'rpc_interactcom_collect_back'
            self.assertEqual(await self.rpc(peer, 'rpc_interactcom_collect', wire, tool_id, back=back), [0])
            state = self.snapshot(role)['interactcom_skill']
            if cancel:
                await peer.call('rpc_abandon_collect', b'E_GIVEUP')
                await peer.wait_for(lambda: not self.snapshot(role)['interactcom_skill']['collect'],
                                    desc='interrupted')
                self.assertNotIn('tools_durability', self.snapshot(role)['identity_stuffs_data'][tool_id])
                return
            end = state['collect']['end_ms'] / 1000
            back = 'rpc_interactcom_finish_collect_back'
            self.assertEqual(await self.rpc(peer, 'rpc_ahead_finish_collect', wire, back=back), [109306])
            with patch.object(life, 'time', SimpleNamespace(time=lambda: end + 1)):
                self.assertEqual(await self.rpc(peer, 'rpc_ahead_finish_collect', wire, back=back), [0])

        recipes = (3011, 3021, 3031, 3071, 4021, 2045)
        copper = tw.get('chamber_items', 307001)['price']

        def supplies(data):
            # Fixtures are limited to the two starter stations, formula scrolls,
            # secondary materials and funds. No tools, harvested goods or medicine.
            data['base']['gold'] = 7000 + 4 * copper
            items = [(911001, 1), (912001, 1), (341001, 3), (341002, 1), (341003, 1), (341018, 1)]
            items.extend((tw.get('recipe_to_stuff_no', n)['stuff_no'], 1) for n in recipes)
            item_routing.grant_stacks(data, tw, items, bind=0)
            for recipe in recipes:
                no = tw.get('recipe_to_stuff_no', recipe)['stuff_no']
                scroll = next(k for k, v in item_entries(data['normal_stuffs_data']) if v['No'] == no)
                self.assertEqual(life.learn_formula(data, tw, scroll), 0)

        await self.edit(role, supplies)
        _, code, _ = await self.rpc(peer, 'chamber_buy', 307001, 4, copper, back='chamber_event')
        self.assertEqual(code, 0)
        for kind, skill in ((0, 1), (0, 2), (0, 3), (0, 4), (1, 2), (1, 3), (1, 4)):
            code, _ = await self.rpc(peer, 'interact_com_learn_skill', kind, skill, 1,
                                     back='interact_com_learn_skill_back')
            self.assertEqual(code, 0)
        def make(data, *numbers):
            for n in numbers:
                row = tw.get('com_formula', n)
                station = {2: 3, 3: 5, 4: 8}[row['type']]
                stamp = max(int(time.time()), data['interactcom_skill'].get('craft_until', 0))
                output = life.craft_formula(data, tw, station, n, '-1', stamp,
                                            rng=SimpleNamespace(random=lambda: 0.0))
                self.assertEqual(output['No'], row['stuff_no'])

        # Only the test installs additional candidates pending runtime.py integration.
        with patch.object(self.world, 'tw', tw), patch.object(self.world, 'candidates', candidates):
            for serial in (100191, 100194, -1725, 100224, 100225, 100226):
                await collect(serial, None)
            await self.edit(role, lambda data: make(data, 3011, 3021, 3031))
            await collect(100203, 348008, cancel=True)
            await collect(100203, 348008)
            await collect(-298, 348013)
            await collect(100241, 348018)
            await self.edit(role, lambda data: make(data, 3071, 4021))
            await collect(243, 348003)
        await self.edit(role, lambda data: make(data, 2045, 2045, 2045))
        await self.restart()
        _, role = await self.resume(0)
        state = self.snapshot(role)
        stacks = {v['No']: v for _, v in item_entries(state['identity_stuffs_data'])}
        self.assertEqual((stacks[904002]['wrap_count'], stacks[905002]['wrap_count']), (16, 11))
        self.assertEqual(stacks[906002]['wrap_count'], 9)
        self.assertEqual(stacks[911001]['tools_durability'], 49)
        self.assertEqual(stacks[912001]['tools_durability'], 63)
        self.assertEqual(stacks[910001]['tools_durability'], 41)
        self.assertEqual(stacks[348008]['tools_durability'], 222)
        self.assertEqual(stacks[348013]['tools_durability'], 178)
        self.assertEqual(stacks[348003]['tools_durability'], 220)
        self.assertEqual(self.item_count(role, 316002), 3)
        self.assertEqual(self.base(role)['vitality'], 6000 - 6 - 14 - 40 - 60 - 90 - 3 - 6)
        # Verify the exact 11037 option against the same debit helper as guild_tasks.objective.
        row = self.tw.get('tasks', 11037)
        option = row['normal_stuffs_no'][0].index((316002,))
        qty, = row['normal_stuffs_num'][0][option]
        iid = next(k for k, v in item_entries(state['normal_stuffs_data']) if v['No'] == 316002)
        targets = {'normal_stuffs_num': {316002: qty}}
        submitted = {iid: dict(No=316002, count=qty)}
        self.assertTrue(task_materials.take(state, self.tw, targets, submitted))
        self.assertFalse(task_materials.take(state, self.tw, targets, submitted))

    async def test_cancellation_during_purchase_cannot_leave_seller_stale(self):
        _, seller = await self.new_peer(0)
        _, buyer = await self.new_peer(1)
        dish = 3158242
        price = self.tw.get('chef_commerce_shop_goods', dish)['price']
        listing = {}

        def prepare(data):
            data['identity']['new_identity'] = 1
            data['base'].update(gold=1000, silver=0)
            item_routing.grant_stacks(data, self.tw, [(dish, 1)], bind=0)
            iid, = (key for key, item in item_entries(data[special.DISHES]) if item['No'] == dish)
            code, sale = special.shop_sell(data, self.tw, int(time.time()), iid, price, [], market=True)
            self.assertEqual(code, 0)
            listing.update(sale)

        await self.edit(seller, prepare)
        await self.edit(buyer, lambda d: d['base'].update(silver=price))
        change = self.world.change_locked
        committed = asyncio.Event()
        resume = asyncio.Event()

        async def after_commit(*args, **kwargs):
            receipt = await change(*args, **kwargs)
            if args[0] is buyer and args[1].startswith('chef.'):
                committed.set()
                await resume.wait()
            return receipt

        with patch.object(self.world, 'change_locked', after_commit):
            task = asyncio.create_task(special.shop_purchase(
                buyer.session, seller.session.entity.wire_id, listing['sid'], price, dish))
            try:
                await asyncio.wait_for(committed.wait(), 5)
                task.cancel()
            finally:
                resume.set()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertEqual(self.base(buyer)['silver'], 0)
        self.assertEqual(self.base(seller)['silver'], 126)
        self.assertFalse(self.snapshot(seller)[special.SHOP])
        await self.restart()
        _, seller = await self.resume(0)
        _, buyer = await self.resume(1)
        self.assertEqual(self.base(seller)['silver'], 126)
        self.assertFalse(self.snapshot(seller)[special.SHOP])
        self.assertEqual(self.item_count(buyer, dish), 1)

    async def test_wired_live_rpc_hooks_over_tcp(self):
        # Verify post-merge RPC wiring: chef cook/sell/buy, formula scroll use, workshop craft & scene candidates.
        chef, seller = await self.new_peer(0)
        customer, buyer = await self.new_peer(1)
        await self.rpc(chef, 'new_identity_confirm_identity', 1, 0, back='new_identity_do_event')
        dish = 3158242
        price = self.tw.get('chef_commerce_shop_goods', dish)['price']
        await self.edit(seller, lambda d: (
            d['base'].update(gold=2000),
            item_routing.grant_stacks(d, self.tw, [(3158910, 1), (911001, 1), (343052, 1),
                                                   (904002, 2), (341004, 2), (910001, 1)], bind=0),
        ))
        await self.edit(buyer, lambda d: d['base'].update(silver=price))
        cooked, = await self.rpc(chef, 'rpc_elite_chef_cook', process(), back='rpc_elite_chef_cook_back')
        self.assertEqual((cooked['errcode'], cooked['data']['stuff_no']), (0, dish))
        listed, = await self.rpc(chef, 'rpc_elite_chef_shop_sell', cooked['data']['stuff_id'], price, [],
                                 back='rpc_elite_chef_shop_do_event')
        self.assertEqual(listed['e_c'], 0)
        bought, = await self.rpc(customer, 'rpc_elite_chef_shop_buy', seller.session.entity.wire_id,
                                 listed['data']['sid'], price, dish, back='rpc_elite_chef_shop_do_event')
        self.assertEqual((bought['e_c'], self.item_count(buyer, dish)), (0, 1))
        scroll = next(k for k, v in item_entries(self.snapshot(seller)['normal_stuffs_data']) if v['No'] == 343052)
        self.assertEqual((await self.rpc(chef, 'rpc_use_stuff', scroll, back='rpc_stuff_operation_back'))[:2], [1, 0])
        await self.rpc(chef, 'interact_com_learn_skill', 1, 2, 1, back='interact_com_learn_skill_back')
        # com_formula[2032] succeeds 90% of the time. Exercise the successful
        # wire result here; test_wave3d1_tables also verifies a failed roll.
        with patch.object(life.day_play.RANDOM, 'random', return_value=0.0):
            reply = await self.rpc(chef, 'rpc_formula_synthetic', 3, 2032, '-1', back='rpc_stuff_operation_back')
        self.assertEqual(reply, [13, 0, {'No': 315001, 'formula_id': 2032}])
        self.assertEqual(self.item_count(seller, 315001), 1)
        await self.arrive(chef, seller, 5)
        world_nos = {a.template for a in self.world.candidates(5, viewer=seller).values()}
        self.assertIn(9043, world_nos)
