"""TW 63.1.1.79 server-only draft. TCP plus a cold restart of each temporary database."""
from unittest.mock import patch

from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import equipment, mail, mounts, trade
from hjyy.services.task_items import item_entries
from tests.integration import test_dungeon_coop as coop, test_wave3f_economy as economy
from tests.integration.lv129_support import Loopback
from tests.simulator.client import CHARACTER
from tests.unit.test_personal_plans import FACE, PREVIEW
from tests.unit.test_wave9b_contracts import SALVAGED


class Panels(Loopback):
    sale = economy.Economy.sale

    async def test_full_mail_then_decompose_fifteen_and_claim_once(self):
        peer, role = await self.new_peer(0, level=69)
        ids = []

        def fill(state):
            bag = state[equipment.BAG]
            count = bag['capacity'] - len(list(item_entries(bag)))
            ids.extend(equipment.grant(state, self.tw, no) for no in SALVAGED)
            for _ in range(count - len(SALVAGED)):
                equipment.grant(state, self.tw, 101160)

        await self.edit(role, fill)
        owner = role.session.char.id
        eid = await mail.send_mail(self.server, owner, title='明月垂杨', content='',
                                   reward={'stuffs': [(101160, 1)]})
        back = 'rpc_email_receive_email_reward_back'
        for name, arg in [('rpc_email_receive_email_reward', eid),
                          ('rpc_email_receive_multi_emails_reward', [eid])]:
            self.assertEqual(await self.rpc(peer, name, 3, arg, back=back), [112051, 3, eid.encode()])
        self.assertEqual(await self.scalar('SELECT is_claimed FROM character_emails WHERE eid=?', eid), 0)
        clear = 'rpc_clear_equip_by_decompose_back'
        coop.IDX_MAP[calculate_rpc_index(clear)] = clear
        start = len(peer.raw.notices)
        await peer.call('rpc_decompose_multi_stuffs', ids)
        await peer.wait_for(lambda: peer.has_rpc(clear))
        self.assertEqual([(name, data) for name, data in peer.inbox
                          if name in ('rpc_stuff_operation_back', clear)], [
            ('rpc_stuff_operation_back', [18, 0, {'stuff_no': SALVAGED[0]}]),
            (clear, [0, {'stuffs': {302003: 15}}])])
        self.assertEqual([d['reward'] for n, d in peer.raw.notices[start:] if n == 'rpc_reward_recieve'],
                         [dict(tokens=[], stuffs=[[302003, 15]], special_stuffs=[])])
        await self.restart()
        peer, role = await self.resume(0)
        self.assertEqual(len(list(item_entries(self.snapshot(role)[equipment.BAG]))), 15)
        self.assertEqual(self.item_count(role, 302003), 15)
        for code in (0, mail.ERR_EMAIL_RECEIVE_AGAIN):
            self.assertEqual(await self.rpc(peer, 'rpc_email_receive_email_reward', 3, eid, back=back),
                             [code, 3, eid.encode()])
        self.assertEqual(len(list(item_entries(self.snapshot(role)[equipment.BAG]))), 16)

    async def test_partial_stall_sale_push_and_pull_render_same_info(self):
        seller, owner = await self.new_peer(0, level=69)
        await seller.call('loading_completed', {})
        await seller.wait_for(lambda: owner.mail_login_task is not None)
        buyer, other = await self.new_peer(1, level=69)
        item = 304001
        price = self.tw.get('peddler_items', item)['price']
        key = await self.grant(owner, item, 2)
        await self.edit(owner, lambda s: s['base'].update(gold=trade.stall_fee(
            self.tw, trade.PEDDLER, price * 2)))
        await self.edit(other, lambda s: s['base'].update(silver=price))
        with patch.object(trade, 'clock', return_value=trade.clock()) as clock:
            sid = (await self.sale(seller, 'peddler_sell', key, 2, price))['ID']
            clock.return_value += trade.listing_delay(self.tw, trade.PEDDLER, item) + 1
            await self.sale(buyer, 'peddler_buy', owner.session.entity.wire_id, sid, 1, price, item,
                            self.config.server_id)
        _, pushed = await seller.wait_rpc('rpc_email_receive_email', lambda a: a[1]['etype'] == 1)
        self.assertEqual(pushed['info'], dict(sender_npc=14, tran_num=1, stuff_no=item,
                                              stuff_num=1, price=92, price_type=2))
        await self.restart()
        seller, owner = await self.resume(0)
        _, letters, _, _ = await self.rpc(seller, 'rpc_email_pull_emails', 1, 0, 50,
                                          back='rpc_email_pull_emails_back')
        self.assertEqual([e['info'] for e in letters if e['eid'] == pushed['eid']], [pushed['info']])
        self.assertEqual((await self.sale(seller, 'peddler_draw_money', sid))['money'], 92)

    async def test_life_values_follow_the_equipped_anqi(self):
        peer, role = await self.new_peer(0, level=69)
        async def panel():
            return (await self.rpc(peer, 'life_attr_fetch_attrs', back='life_attr_fetch_attrs_back'))[0]
        expected = dict(power=0, endur=0, fate=0, night=0, equip_hit=0, equip_hit_def=0, temp=0, hum=0)
        self.assertEqual(await panel(), expected)
        key = await self.grant(role, 902001)
        self.assertEqual(await self.rpc(peer, 'rpc_anqi_equip', 1, 902001, key, back='anqi_equip'), [0, {}])
        expected['equip_hit'] = self.tw.get('anqis', 902001)['hit_rate']
        self.assertEqual(await panel(), expected)
        await self.restart()
        peer, role = await self.resume(0)
        self.assertEqual(await panel(), expected)

    async def test_peach_horse_and_wardrobe_server_callbacks(self):
        # The HTTP initialization of ClothMain is independent of these GS
        # callbacks. This test exercises only the local game socket.
        with patch.dict(CHARACTER, PREVIEW):
            peer, role = await self.new_peer(0, level=69)
        key = await self.grant(role, 206043)
        yayun = 'rpc_yayun_achieve_finish'
        coop.IDX_MAP[calculate_rpc_index(yayun)] = yayun
        self.assertEqual(await self.rpc(peer, 'rpc_use_stuff', key, back='rpc_stuff_operation_back'),
                         [1, 0, {'No': 206043}])
        self.assertEqual(await self.read_event(peer, yayun), [152, []])
        await peer.call('rpc_dress_mount_by_No', 39, mounts.LAND)
        back = 'rpc_makeup_event_back'
        for slot in (1, 2):
            self.assertEqual(await self.rpc(peer, FACE, PREVIEW, slot, back=back),
                             [dict(err=0, event=FACE.encode(), data={})])
        self.assertEqual(peer.props['mounts_data']['dress_mount'], 39)
        await self.restart()
        peer, role = await self.resume(0)
        self.assertEqual(peer.props['mounts_data']['has_mounts'][39], -1)
        self.assertEqual(peer.props['mounts_data']['dress_mount'], 39)
        for slot in (1, 2):
            await peer.call(FACE, PREVIEW, slot)
        await self.rpc(peer, 'life_attr_fetch_attrs', back='life_attr_fetch_attrs_back')
        self.assertEqual(peer.take(back), [])
        self.assertEqual(peer.take(yayun), [])
