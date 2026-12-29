"""EW6 #9 on localhost TCP and a temporary SQLite database. server-only draft."""
from hjyy.services import bag_decompose as salvage, shop
from hjyy.services.task_items import NORMAL_BAG, item_entries
from hjyy.sync.b1_bag_daily import LIMITED
from hjyy.sync.schema import View
from tests.integration.lv129_support import Loopback


class ShopAndRecycle(Loopback):
    def cards(self, peer, sold=None):
        # TimeLimitShopService:60–77 gets stuff_id from the entry itself.
        # The simulator decodes map keys to text and string values to bytes.
        window = peer.props[LIMITED]
        cfg = self.tw.get('tlshop_settings', 1)
        self.assertEqual(window['ts_end'] - window['ts_start'], cfg['last_time'])
        self.assertEqual(len(window['item_sort_list']), cfg['recommend_sum'])
        entries = {k: v for k, v in window.items() if k.isdecimal()}
        self.assertCountEqual(window['item_sort_list'], [k.encode() for k in entries])
        for key, card in entries.items():
            self.assertEqual(card['ID'], key.encode())
            row = self.tw.get('tlshop_items', int(card['ID']))
            self.assertNotEqual(row['stuff_no'], 500669)
            self.assertEqual(card, dict(
                ID=key.encode(), No=row['stuff_no'], price=row['real_price'],
                original_price=row['original_price'], currency_type=row['currency_type'],
                count=int(card['ID'] == sold), count_limit=row['purchase_limit']))
        return [entries[k.decode()] for k in window['item_sort_list']]

    async def test_both_schools_buy_from_login_cards_without_an_open_rpc(self):
        cfg = self.tw.get('tlshop_settings', 1)
        blocked = next(str(k) for k, r in self.tw.rows['tlshop_items'].items()
                       if r['stuff_no'] == 500669)
        for i, school in enumerate((4, 3)):
            await self.new_peer(i, school=school, level=cfg['unlock_level'])
        await self.restart()
        purchases = []
        method = 'rpc_tlshop_buy'
        for i in range(2):
            peer, role = await self.resume(i)
            card = self.cards(peer)[0]
            key, price = card['ID'], card['price']
            self.assertEqual((card['count'], card['count_limit']), (0, 1))
            end = peer.props[LIMITED]['ts_end']
            await self.edit(role, lambda state: state['base'].update(diamond=2 * price,
                                                                     free_diamond=0))
            self.assertEqual(await self.rpc(peer, method, blocked, 1, back=method),
                             [shop.FORBIDDEN, []])
            self.assertEqual(self.base(role)['diamond'], 2 * price)
            self.assertEqual(await self.rpc(peer, method, key, 1, back=method), [0, [key, 1]])
            self.assertEqual(peer.props[LIMITED][key.decode()]['count'], 1)
            self.assertEqual(peer.props['base']['diamond'], price)
            self.assertEqual([item['wc'] for _, item in item_entries(peer.props[NORMAL_BAG])
                              if item['No'] == card['No']], [1])
            token, gift = self.tw.get('tlshop_items', int(key))['purchase_gift']
            self.assertEqual(peer.props['base']['festival_coins'][token], gift)
            self.assertNotIn('ID', self.snapshot(role)[LIMITED][key.decode()])
            self.assertNotIn(LIMITED, role.actor.properties.snapshot(View.OBSERVER))
            purchases.append((key, card['No'], price, end))
        await self.restart()
        for i, (key, no, price, end) in enumerate(purchases):
            peer, role = await self.resume(i)
            self.assertIn(key, [card['ID'] for card in self.cards(peer, sold=key)])
            self.assertEqual(peer.props[LIMITED]['ts_end'], end)
            self.assertEqual(await self.rpc(peer, method, key, 1, back=method), [shop.LIMIT, []])
            self.assertEqual(peer.props['base']['diamond'], price)
            self.assertEqual(self.item_count(role, no), 1)

    async def test_refresh_inserts_projected_cards_and_rejects_unlisted_items(self):
        peer, role = await self.new_peer(0, level=109)
        self.assertEqual(peer.props[LIMITED]['item_sort_list'], [])
        self.assertEqual(await self.rpc(peer, 'rpc_tlshop_open', '20004',
                                        back='rpc_tlshop_refresh'), [])
        self.cards(peer)
        self.assertNotIn('20004', self.snapshot(role)[LIMITED])

    async def test_single_dish_receipt_then_batch_and_restart(self):
        peer, role = await self.new_peer(0, school=4, level=129)
        no = 314051  # EW6 P14028, G32, one serving in bag-recycled.json
        key = await self.grant(role, no)
        await peer.wait_for(lambda: key in peer.props[NORMAL_BAG], desc='dish delivered')
        raw_id = peer.props[NORMAL_BAG][key]['ID']
        method, back = 'rpc_decompose_stuff', 'rpc_stuff_operation_back'
        # Only the zero-based button at index 0 exists for this dish.
        self.assertEqual((await self.rpc(peer, method, raw_id, 1, 1, back=back))[:2],
                         [salvage.SINGLE, salvage.BAD_INPUT])
        self.assertEqual(self.item_count(role, no), 1)
        self.assertEqual(self.base(role).get('caipinjifen', 0), 0)
        start = len(peer.raw.notices)
        self.assertEqual(await self.rpc(peer, method, raw_id, 1, 0, back=back),
                         [salvage.SINGLE, 0, {'No': no}])
        self.assertNotIn(key, peer.props[NORMAL_BAG])
        self.assertEqual(peer.props['base']['caipinjifen'], 30)
        self.assertNotIn('caipinjifen', role.actor.properties.snapshot(View.OBSERVER)['base'])
        self.assertEqual((await self.rpc(peer, method, raw_id, 1, 0, back=back))[1], salvage.BAD_ID)
        tokens = [pair for name, data in peer.raw.notices[start:] if name == 'rpc_reward_recieve'
                  for pair in data['reward']['tokens']]
        self.assertEqual(tokens, [[65, 30]])
        self.assertFalse(any(k[0] == 'decompose' for k in self.server.gaps.counts))
        await self.restart()
        peer, role = await self.resume(0)
        self.assertNotIn(key, peer.props[NORMAL_BAG])
        self.assertEqual(peer.props['base']['caipinjifen'], 30)
        keys = [await self.grant(role, no, 3), await self.grant(role, 313050)]
        reply = await self.rpc(peer, 'rpc_decompose_multi_stuffs', keys, [2, 1], back=back)
        self.assertEqual(reply, [salvage.MULTI, 0, {'stuff_no': no}])
        self.assertEqual(peer.props['base']['caipinjifen'], 100)
        self.assertFalse(any(k[0] == 'decompose' for k in self.server.gaps.counts))
        await self.restart()
        peer, role = await self.resume(0)
        self.assertEqual(peer.props['base']['caipinjifen'], 100)
        self.assertEqual(peer.props[NORMAL_BAG][keys[0]]['wc'], 1)
        self.assertNotIn(keys[1], peer.props[NORMAL_BAG])
