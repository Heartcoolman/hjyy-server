"""Personal jinglian notices over the real loopback protocol and temporary SQLite."""
from hjyy.services import equipment
from hjyy.sync.schema import View
from tests.integration.test_dungeon_coop import IDX_MAP
from tests.integration.lv129_support import Loopback


class PurifyHint(Loopback):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        IDX_MAP[self.server.rpc_catalog.get('rpc_notice_pop').index] = 'rpc_notice_pop'

    async def wear(self, player, number, spare=None):
        def setup(state):
            key = equipment.grant(state, self.tw, number)
            equipment.move(state, self.tw, key, remove=False)
            if spare:
                equipment.grant(state, self.tw, spare)
        await self.edit(player, setup)

    async def barrier(self, peer):
        await self.rpc(peer, 'rpc_get_attr', [b'XIUWEI'], back='rpc_get_attr_back')

    def check_tip(self, args):
        code, (text,) = args
        self.assertEqual(code, 152216)
        self.assertEqual(text.decode(), '請先穿戴100級以上的武器或首飾，再進行精煉。')

    async def test_empty_tab_is_private_and_only_counts_worn_equipment(self):
        peer, role = await self.new_peer(0, level=129, school=4)
        other, _ = await self.new_peer(1, level=129)
        await self.wear(role, 101444, spare=101446)
        await peer.call('loading_completed', {})
        await peer.call('rpc_gameplay_open_one', 65)
        await self.barrier(peer)
        self.assertEqual(peer.seen('rpc_notice_pop'), [])
        self.assertNotIn(114, peer.props['gameplay_opening']['has_open'])
        self.check_tip(await self.rpc(peer, 'rpc_gameplay_open_one', 114, back='rpc_notice_pop'))
        await peer.call('rpc_gameplay_open_one', 114)
        await peer.call('loading_completed', {})
        await self.barrier(peer)
        await self.barrier(other)
        self.assertEqual(peer.seen('rpc_notice_pop'), [])
        self.assertEqual(other.seen('rpc_notice_pop'), [])
        self.assertTrue(peer.props['gameplay_opening']['has_open'][114])
        self.assertNotIn('purify_hint_sent', peer.props['gameplay_opening'])
        self.assertNotIn('gameplay_opening', role.actor.properties.snapshot(View.OBSERVER))

    async def test_existing_acknowledgement_retries_once_and_survives_restart(self):
        peer, role = await self.new_peer(0, level=129, school=4)
        await self.wear(role, 101444)
        await self.edit(role, lambda s: s.update(gameplay_opening={'has_open': {114: True}}))
        peer, role = await self.reconnect(peer, role)
        self.check_tip(await self.rpc(peer, 'loading_completed', {}, back='rpc_notice_pop'))
        await self.barrier(peer)
        self.assertTrue(self.snapshot(role)['gameplay_opening']['purify_hint_sent'])
        await self.restart()
        peer, role = await self.resume(0)
        await peer.call('loading_completed', {})
        await self.barrier(peer)
        self.assertEqual(peer.seen('rpc_notice_pop'), [])
        self.assertEqual(peer.props['gameplay_opening'], {'has_open': {114: 1}})

    async def test_level_gate_and_eligible_weapon_or_jewellery_are_silent(self):
        for index, (level, number) in enumerate(((99, 101444), (100, 101446), (129, 109407))):
            peer, role = await self.new_peer(index, level=level, school=4)
            await self.wear(role, number)
            await peer.call('rpc_gameplay_open_one', 114)
            await peer.call('loading_completed', {})
            await self.barrier(peer)
            self.assertEqual(peer.seen('rpc_notice_pop'), [])
            self.assertEqual(114 in peer.props.get('gameplay_opening', {}).get('has_open', {}), level >= 100)
