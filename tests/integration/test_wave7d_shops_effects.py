"""TW 63.1.1.79, loopback TCP and temporary SQLite only. server-only draft."""
import time

from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import equipment, mall, p8_achieve_book as book, replace_effects as effects, shop
from hjyy.services.task_items import NORMAL_BAG, item_entries
from hjyy.sync.store import Checkpoints
from tests.integration.lv129_support import Loopback
from tests.integration.test_dungeon_coop import IDX_MAP


class Shops(Loopback):
    async def test_refused_offers_and_three_skill_effects_in_two_views(self):
        peer, player = await self.new_peer(0, level=129, school=1)
        observer, _ = await self.new_peer(1, level=129, school=1)
        guid = player.actor.guid
        await observer.wait_for(lambda: guid in observer.nearby)
        self.assertEqual(peer.props[effects.ROOT]['bag'], {})
        await self.edit(player, lambda s: s['base'].update(diamond=100000, festival_coins={2000: 100000}))
        before = self.snapshot(player)
        for kind, no in ((6, 1), (0, 171), (0, 26), (0, 194), (13, 21)):
            self.assertEqual(await self.rpc(peer, 'mall_buy', kind, no, 1, back='rpc_mall'),
                             [b'buy', mall.FORBIDDEN, {}])
        for shop_no, item in ((222, 1), (15, 15)):
            self.assertEqual(await self.rpc(peer, 'rpc_shop_buy', shop_no, item, 1, back='rpc_shop_buy'),
                             [mall.FORBIDDEN, shop_no, []])
        after = self.snapshot(player)
        for root in ('base', NORMAL_BAG, 'homeworld_stuffs_data', 'pet_stuffs_data', 'mall_data', 'bind_diamond'):
            self.assertEqual(after.get(root), before.get(root))
        back = 'rpc_replace_ef_equip'
        self.assertEqual(await self.rpc(peer, back, 4, back=back), [effects.NOT_UNLOCKED, {}])
        notice = 'rpc_yayun_achieve_finish'
        IDX_MAP[calculate_rpc_index(notice)] = notice
        score = before['yayun_achieve']['charm_score']
        for sale, source, no, aid in ((13, 204012, 1, None), (14, 204015, 4, 165), (15, 204019, 7, 162)):
            if sale == 14:
                self.assertEqual(await self.rpc(peer, 'rpc_shop_buy', 15, 79, 1, back='rpc_shop_buy'),
                                 [0, 15, [[79, 1]]])
            else:
                self.assertEqual(await self.rpc(peer, 'mall_buy', 4, sale, 1, back='rpc_mall'),
                                 [b'buy', 0, dict(type_no=4, No=sale, count=1)])
            key, = (k for k, v in item_entries(self.snapshot(player)[NORMAL_BAG]) if v['No'] == source)
            self.assertEqual(await self.rpc(peer, 'rpc_use_stuff', key.encode(), back='rpc_stuff_operation_back'),
                             [1, 0, {'No': source}])
            self.assertNotIn(key, self.snapshot(player)[NORMAL_BAG])
            if source == 204015:
                self.assertEqual(peer.props[effects.ROOT]['bag'][4]['expire_ts'], 0)
                self.assertEqual(peer.props['yayun_achieve']['charm_score'], score + 70)
            if aid:
                score += self.tw.get('yayun_achievement', aid)['charm_num']
                self.assertEqual(await self.read_event(peer, notice), [aid, []])
            self.assertEqual(peer.props['yayun_achieve']['charm_score'], score)
            self.assertNotIn('ts', peer.props[effects.ROOT]['bag'][no])
            self.assertEqual(await self.rpc(peer, back, no, back=back), [0, {}])
            await observer.wait_for(lambda: observer.nearby[guid].get(effects.ROOT, {}).get('equip_no') == no)
            self.assertEqual(set(observer.nearby[guid][effects.ROOT]), {'equip_no', 'fly_no', 'effects'})
            self.assertNotIn('yayun_achieve', observer.nearby[guid])
            self.assertEqual(await self.rpc(peer, 'rpc_replace_ef_unequip', no, back=back), [0, {}])
            await observer.wait_for(lambda: observer.nearby[guid][effects.ROOT]['equip_no'] == 0)
        self.assertEqual(await self.rpc(peer, back, 1, back=back), [0, {}])
        root = self.snapshot(player)[effects.ROOT]
        self.assertEqual(root['bag'][1]['expire_ts'] - root['bag'][1]['ts'], 720 * 3600)
        await self.restart()
        peer, player = await self.resume(0)
        self.assertEqual(self.snapshot(player)[effects.ROOT], root)
        self.assertEqual(peer.props['yayun_achieve']['charm_score'], score)

        def expired(state):
            end = int(time.time()) - 1
            state[effects.ROOT]['bag'][1].update(ts=end - 720 * 3600, expire_ts=end)
            return b'expired'

        # Exercise the live world tick, then log in with the same expired slot.
        await self.edit(player, expired)
        await peer.wait_for(lambda: peer.props[effects.ROOT]['equip_no'] == 0)
        self.assertEqual(set(peer.props[effects.ROOT]['bag']), {4, 7})
        self.assertEqual(await self.rpc(peer, back, 1, back=back), [effects.NOT_UNLOCKED, {}])
        props = player.actor.properties
        await self.restart()

        def offline(state):
            state[effects.ROOT] = root
            return expired(state)

        with Checkpoints(self.config.database) as db:
            saved = db.load(props.entity_id, props.guid, props.schema, props.version, {})
            db.delivered(db.execute(props.entity_id, saved, 'expired_effect', offline))
        peer, player = await self.resume(0)
        self.assertEqual(peer.props[effects.ROOT]['equip_no'], 0)
        self.assertEqual(set(peer.props[effects.ROOT]['bag']), {4, 7})
        self.assertEqual(peer.props['yayun_achieve']['charm_score'], score)

    async def test_four_wallets_and_native_equipment_rolls_survive_restart(self):
        peer, player = await self.new_peer(0, level=129, school=1)
        goods = {no: self.tw.get('npcshop_items', no) for no in (21, 241, 302, 627)}

        def fund(state):
            for row in goods.values():
                root, field = shop.TOKENS[row['currency_type']]
                state[root][field] = row['price']

        await self.edit(player, fund)
        initial = self.snapshot(player)
        for no, row in goods.items():
            root, field = shop.TOKENS[row['currency_type']]
            self.assertEqual(await self.rpc(peer, 'npcshop_buy', no, 1, back='rpc_npcshop'),
                             [b'buy', 0, {'errcode': 0}])
            self.assertEqual(peer.props[root][field], 0)
            self.assertEqual(peer.props[shop.SHOP][no], {'ID': no, 'count': 1})
        self.assertEqual(await self.rpc(peer, 'npcshop_buy', 21, 1, back='rpc_npcshop'),
                         [b'buy', shop.LIMIT, {'errcode': shop.LIMIT}])
        before = self.snapshot(player)
        added = before[equipment.BAG].keys() - initial[equipment.BAG].keys()
        self.assertEqual(sorted(before[equipment.BAG][key]['No'] for key in added), [102103, 103125, 103125])
        self.assertEqual(self.item_count(player, 502002), 1)
        await self.restart()
        peer, player = await self.resume(0)
        restored = self.snapshot(player)
        for row in goods.values():
            root, field = shop.TOKENS[row['currency_type']]
            self.assertEqual(restored[root][field], 0)
        self.assertEqual(restored[equipment.BAG], before[equipment.BAG])
        self.assertEqual(restored[shop.SHOP], before[shop.SHOP])
        self.assertEqual(self.item_count(player, 502002), 1)

    async def test_yayun_rank_bound_diamond_and_both_material_currencies(self):
        peer, player = await self.new_peer(0, level=129)
        await self.edit(player, lambda s: s['base'].update(festival_coins={2000: 10000}))

        async def order(no, count=1, code=0):
            result = await self.rpc(peer, 'rpc_shop_buy', 12, no, count, back='rpc_shop_buy')
            self.assertEqual(result, [code, 12, [] if code else [[no, count]]])

        await order(51, code=book.SHOP_LEVEL)
        self.assertEqual(self.base(player)['festival_coins'][2000], 10000)
        await order(1)
        await order(3)
        self.assertEqual(self.item_count(player, 301820), 0)
        self.assertEqual(self.item_count(player, 501003), 1)
        await order(1032)
        price = self.tw.get('yayun_shop_item', 195)['price']
        await self.grant(player, 397607, price - 1)
        await order(195)
        self.assertEqual(self.item_count(player, 397607), 0)
        await order(195, code=book.SHOP_COUNT)
        await self.edit(player, lambda s: s['equip_views']['has_views'].update({830: -1, 831: -1}))
        await order(51, 20)
        await order(51, code=book.SHOP_COUNT)
        self.assertEqual(self.item_count(player, 301820), 20)
        before = self.snapshot(player)
        self.assertEqual(before['base']['festival_coins'][2000], 10000 - 100 - 100 - 20 * 95)
        await self.restart()
        peer, player = await self.resume(0)
        self.assertEqual(self.snapshot(player)[book.SHOP], before[book.SHOP])
        self.assertEqual(self.item_count(player, 301820), 20)
        await order(51, code=book.SHOP_COUNT)
