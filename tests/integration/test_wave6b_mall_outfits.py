"""TW 63.1.1.79, local TCP and disposable SQLite only. server-only draft."""
from copy import deepcopy
import time

from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import mall, mounts, stacks
from hjyy.services.task_items import NORMAL_BAG, item_entries
from hjyy.sync.schema import View
from tests.integration import test_dungeon_coop as coop
from tests.integration.lv129_support import Loopback


class MallOutfits(Loopback):
    async def buy(self, peer, no=150, count=1, error=0):
        reply = await self.rpc(peer, 'rpc_shop_buy', 15, no, count, back='rpc_shop_buy')
        self.assertEqual(reply, [error, 15, [] if error else [[no, count]]])

    async def test_bound_weekly_quota_frame_replay_and_cold_restart(self):
        peer, player = await self.new_peer(0, level=129)
        await self.edit(player, lambda s: s['base'].update(diamond=800, festival_coins={2000: 4800}))
        await self.buy(peer, no=3, error=mall.MALL_NO)  # real gap in the 150-row table
        await self.buy(peer, count=0, error=mall.INVALID)
        await self.buy(peer)
        # Redeliver the same Gate frame before the next genuine click.
        await self.routes.by_name['rpc_shop_buy'].handler(player.session, 'rpc_shop_buy', (15, 150, 1))
        self.assertEqual(await self.read_event(peer, 'rpc_shop_buy'), [0, 15, [[150, 1]]])
        self.assertEqual(self.item_count(player, 3118023), 1)
        for bought in range(2, 6):
            await self.buy(peer)
            self.assertEqual(peer.props['bind_diamond'][150], dict(ID=150, count=bought))
            self.assertEqual(peer.props['base']['festival_coins'][2000], 4800 - bought * 800)
        await self.buy(peer, error=mall.BIND_LIMIT)
        self.assertNotIn('bind_diamond', player.actor.properties.snapshot(View.OBSERVER))
        await self.restart()
        peer, player = await self.resume(0)
        self.assertEqual(peer.props['bind_diamond'][150], dict(ID=150, count=5))
        await self.buy(peer, error=mall.BIND_LIMIT)
        self.assertEqual(self.item_count(player, 3118023), 5)
        self.assertEqual(self.base(player)['festival_coins'][2000], 800)
        self.assertEqual(self.base(player)['diamond'], 800)

    async def test_no_coupon_or_full_bag_never_consumes_quota(self):
        peer, player = await self.new_peer(0, level=129)
        await self.edit(player, lambda s: s['base'].update(diamond=800, festival_coins={2000: 799}))
        await self.buy(peer, error=mall.LACK_MONEY)

        def fill(data):
            data['base']['festival_coins'][2000] = 800
            bag = data[NORMAL_BAG]
            free = bag['capacity'] - len(list(item_entries(bag)))
            self.world.normal_items.grant(data, 206064, free)

        await self.edit(player, fill)
        before = self.snapshot(player)
        await self.buy(peer, error=mall.BAG_FULL)
        after = self.snapshot(player)
        for key in (NORMAL_BAG, 'bind_diamond', 'mall_data'):
            self.assertEqual(before[key], after[key])
        self.assertNotIn(150, after['bind_diamond'])
        self.assertEqual(self.base(player)['festival_coins'][2000], 800)
        self.assertEqual(self.item_count(player, 3118023), 0)

    async def use(self, peer, key, number, code=0):
        reply = await self.rpc(peer, 'rpc_use_stuff', key.encode(), back='rpc_stuff_operation_back')
        self.assertEqual(reply, [stacks.USE, code, {'No': number}])

    async def wear(self, peer, views, off=False):
        rpc = 'rpc_take_off_equip_view' if off else 'rpc_dress_equip_view'
        event, = await self.rpc(peer, rpc, views, 0, back='equips_do_event')
        self.assertEqual(event, dict(event=2, errcode=0, data=dict(type=2 if off else 1, No=views, from_type=0)))

    async def test_effects_activate_dress_undress_expire_and_restore(self):
        peer, player = await self.new_peer(0, level=129)
        observer, _ = await self.new_peer(1)
        await observer.wait_for(lambda: player.actor.guid in observer.nearby)
        coop.IDX_MAP[calculate_rpc_index('equips_do_event')] = 'equips_do_event'
        sources = (211001, 215001, 216001, 215004, 215021, 215026, 215040)
        slots = {}
        for number in sources:
            item = self.tw.get('stuff_items', number)
            no = item['meshes']
            slots[str(self.tw.get('equip_views', no)['view_type'])] = no
            key = await self.grant(player, number)
            await self.use(peer, key, number)
            self.assertEqual(await self.read_event(peer, 'equips_do_event'),
                             [dict(event=1, errcode=0, data=dict(first_active=1, No=no))])
            self.assertNotIn(key, self.snapshot(player)[NORMAL_BAG])
            self.assertIn(str(no), peer.props['equip_views']['has_views'])
        views = list(slots.values())
        self.assertEqual(set(slots), {'13', '15', '16', '17', '18', '19', '26'})
        await self.wear(peer, views)
        self.assertEqual(peer.props['equip_views']['dress_views'], slots)
        public = observer.nearby[player.actor.guid]
        await observer.wait_for(lambda: public['equip_views']['dress_views'] == slots)
        self.assertNotIn('has_views', public['equip_views'])
        await self.wear(peer, views, off=True)
        self.assertFalse(peer.props['equip_views']['dress_views'])
        await observer.wait_for(lambda: not public['equip_views']['dress_views'])
        self.assertFalse({str(no) for no in views} & public['equip_views'].keys())
        await self.wear(peer, views)
        before = deepcopy(peer.props['equip_views']['has_views'])
        await self.restart()
        peer, player = await self.resume(0)
        self.assertEqual(peer.props['equip_views']['dress_views'], slots)
        self.assertEqual(peer.props['equip_views']['has_views'], before)
        # Use the server's actual expiry callback with the last table deadline.
        async with player.lock:
            await self.world.outfits.expire(self.world, player, max(before.values()))
            await self.world.flush_owner(player)
        permanent = {k: no for k, no in slots.items() if before[str(no)] == -1}
        self.assertEqual(set(permanent), {'13', '15', '18', '19'})
        await peer.wait_for(lambda: peer.props['equip_views']['dress_views'] == permanent)
        for key in ('16', '17', '26'):
            self.assertNotIn(str(slots[key]), peer.props['equip_views'])
        # A second timed right expires while offline, before the creation packet.
        await self.use(peer, await self.grant(player, 216001), 216001)
        await self.read_event(peer, 'equips_do_event')
        await self.wear(peer, [slots['16']])
        await self.edit(player, lambda s: s['equip_views']['has_views'].update({slots['16']: int(time.time()) - 1}))
        await self.restart()
        peer, player = await self.resume(0)
        self.assertEqual(peer.props['equip_views']['dress_views'], permanent)
        self.assertEqual(peer.props['equip_views']['has_views'], {str(no): -1 for no in permanent.values()})

    async def test_mount_1611_entitlement_only_and_incomplete_reverse_link(self):
        peer, player = await self.new_peer(0, level=129)
        mount = deepcopy(self.snapshot(player)['mount'])
        await self.use(peer, await self.grant(player, 206143), 206143)
        self.assertEqual(peer.props['mounts_data']['has_mounts'][121], -1)
        for no, code in ((206143, mounts.ALREADY_PERMANENT), (206172, stacks.BAD_ITEM)):
            key = await self.grant(player, no)
            await self.use(peer, key, no, code)
            self.assertIn(key, self.snapshot(player)[NORMAL_BAG])
        self.assertEqual(self.snapshot(player)['mount'], mount)
        await self.restart()
        peer, player = await self.resume(0)
        self.assertEqual(peer.props['mounts_data']['has_mounts'][121], -1)
        self.assertFalse(peer.props['mount']['is_riding'])
        self.assertNotIn(90001, peer.props['mounts_data']['has_mounts'])

    async def test_no_showroom_and_festival_bag_refusals_are_read_only(self):
        peer, player = await self.new_peer(0, level=129)
        await self.grant(player, 367020)
        before = self.snapshot(player)
        msg = dict(event=b'cloakroom_get_showrooms', data={})
        self.assertEqual(await self.rpc(peer, 'rpc_cloakroom_event', msg, back='rpc_cloakroom_event_back'),
                         [dict(msg, e_c=157271)])
        invalid = dict(event=msg['event'], data={'owner_id': player.session.char.id})
        self.assertEqual(await self.rpc(peer, 'rpc_cloakroom_event', invalid, back='rpc_notice_pop'), [168038, []])
        for number, count, content, code in ((4, 1, b'', 121032), (1, 1, b'', 121025),
                                              (4, 11, b'', 121036), (4, 1, b'\xff', 121038),
                                              (4, 0, b'', 3), (14, 1, b'', 131029)):
            reply = await self.rpc(peer, 'hongbao_request_send', number, count, content, b'',
                                   {'added_player_info': {}}, back='hongbao_do_event')
            self.assertEqual(reply, [dict(event=1, errcode=code, data={})])
        for key in (NORMAL_BAG, 'hongbao', 'equip_views'):
            self.assertEqual(self.snapshot(player)[key], before[key])
