"""TW 63.1.1.79 new attributes, owner callbacks and a temporary database."""
from hjyy.services import diamonds, equipment, mail
from hjyy.services.task_items import NORMAL_BAG, item_entries
from hjyy.sync.schema import View
from tests.integration.lv129_support import Loopback


class JadeUnlock(Loopback):
    async def attributes(self, peer, *fields):
        reply, = await self.rpc(peer, 'rpc_get_attr', [k.encode() for k in fields],
                                back='rpc_get_attr_back')
        return reply

    async def use(self, peer, key):
        return await self.rpc(peer, 'rpc_use_stuff', key.encode(), back='rpc_stuff_operation_back')

    async def test_claim_use_socket_and_restart(self):
        peer, role = await self.new_peer(0, level=80, school=4)
        observer, _ = await self.new_peer(1)
        await peer.call('loading_completed', {})
        await peer.wait_for(lambda: role.mail_login_task is not None and role.mail_login_task.done())
        unlock = self.tw.get('new_attr_unlock', 1)
        jade = unlock['item']
        self.assertEqual(await self.attributes(peer, 'IS_DMG_DC', 'DMG_DC_FIRST'), {'DMG_DC_FIRST': 0})
        response, = await self.rpc(peer, 'rpc_diamond_new_prop_unlock', jade, back='shenbing_do_event')
        self.assertEqual(response['errcode'], 0)
        _, letter = await peer.wait_rpc('rpc_email_receive_email')
        self.assertEqual(letter['info']['sysid'], unlock['email'])
        claim = 'rpc_email_receive_email_reward'
        self.assertEqual((await self.rpc(peer, claim, mail.SYS_EMAIL, letter['eid'],
                                         back=claim + '_back'))[0], 0)
        state = self.snapshot(role)
        self.assertEqual(state['dragon_diamond_stuffs_data']['is_send_email_new_prop'], 1)
        self.assertNotIn('DMG_DC_FIRST', state['attr'])
        key, = (k for k, v in item_entries(state[NORMAL_BAG]) if v['No'] == jade)
        self.assertEqual({v['No'] for _, v in item_entries(state[diamonds.BAG])}, {303279, 303289})

        keys = []
        def ring(draft):
            keys.append(equipment.grant(draft, self.tw, 109471))
        await self.edit(role, ring)
        ring_id = keys[0].encode()
        self.assertEqual(await self.rpc(peer, 'rpc_equip_stuff', ring_id,
                                        back='rpc_stuff_operation_back'), [3, 0, {}])

        async def socket(slot, no):
            return (await self.rpc(peer, 'rpc_take_on_diamond', ring_id, slot, no,
                                   back='rpc_take_on_diamond_back'))[1]
        self.assertEqual(await socket(1, 303279), 143109)
        self.assertEqual(await socket(2, 303289), 143110)
        # stuff_func.py:227–229 asks for IS_DMG_DC before waiting for the
        # operation result. A valid grant must be visible at that boundary.
        await peer.call('rpc_use_stuff', key.encode())
        await peer.call('rpc_get_attr', [b'IS_DMG_DC'])
        self.assertEqual(await peer.wait_rpc('rpc_stuff_operation_back'), [1, 0, {'No': jade}])
        flags = {'DMG_DC_FIRST': 1, 'IS_DMG_DC': 1}
        self.assertEqual(await peer.wait_rpc('rpc_get_attr_back'), [flags])
        self.assertEqual(await peer.wait_rpc('rpc_get_attr_back'), [{'IS_DMG_DC': 1}])
        self.assertFalse(observer.has_rpc('rpc_get_attr_back'))
        self.assertFalse(observer.has_rpc('rpc_stuff_operation_back'))
        self.assertNotIn(key, self.snapshot(role)[NORMAL_BAG])
        self.assertEqual(self.snapshot(role)['attr']['DMG_DC_FIRST'], 1)
        for view in (View.OWNER, View.OBSERVER):
            self.assertNotIn('DMG_DC_FIRST', role.actor.properties.snapshot_root('attr', view))
        self.assertEqual(await socket(1, 303279), 112026)
        self.assertEqual(await socket(2, 303289), 112026)
        self.assertEqual(peer.seen('rpc_get_attr_back'), [])
        self.assertEqual(list(item_entries(self.snapshot(role)[diamonds.BAG])), [])

        await self.restart()
        peer, role = await self.resume(0)
        self.assertEqual(await self.attributes(peer, 'IS_DMG_DC'), {'IS_DMG_DC': 1})
        details = {'DMG_DC_FIRST': 1, 'STEADY_DMG_DC': 12, 'STEADY_DMG_WX': 12,
                   'VARI_DMG_DC': 0, 'VARI_DMG_WX': 0}
        self.assertEqual(await self.attributes(peer, *details), details)
        removed = await self.rpc(peer, 'rpc_take_off_diamond', ring_id, 1, back='rpc_take_off_diamond_back')
        self.assertEqual(removed, [112026, 112026, 1, ring_id, 303279])
        changed, = await peer.wait_rpc('rpc_get_attr_back')
        self.assertEqual(changed, dict(details, STEADY_DMG_DC=0, IS_DMG_DC=1))
        self.assertNotIn(key, self.snapshot(role)[NORMAL_BAG])

    async def test_level_duplicate_and_ordinary_item_rejections_keep_inventory(self):
        unlock = self.tw.get('new_attr_unlock', 1)
        peer, role = await self.new_peer(0, level=unlock['level'] - 1)
        jade = unlock['item']
        key = await self.grant(role, jade, 2)
        self.assertEqual(await self.use(peer, key), [1, 112006, {'No': jade}])
        self.assertIn(key, self.snapshot(role)[NORMAL_BAG])
        await self.level(role, unlock['level'])
        self.assertEqual(await self.use(peer, key), [1, 0, {'No': jade}])
        other, = (k for k, v in item_entries(self.snapshot(role)[NORMAL_BAG]) if v['No'] == jade)
        before = self.snapshot(role)
        self.assertEqual(await self.use(peer, other), [1, 105097, {'No': jade}])
        self.assertEqual(self.snapshot(role)[NORMAL_BAG], before[NORMAL_BAG])
        # 397780 shares the button config, but doesn't carry the activation effect.
        unrelated = await self.grant(role, 397780)
        self.assertEqual(await self.use(peer, unrelated), [1, 105097, {'No': 397780}])
        self.assertIn(unrelated, self.snapshot(role)[NORMAL_BAG])
        self.assertEqual(self.server.gaps.counts['stuff', 'rpc_use_stuff', 'unsupported_item'], 1)
        self.assertEqual(self.server.gaps.counts['outfit', 'rpc_use_stuff', 'unknown_view'], 0)
