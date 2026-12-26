"""R5: selecting an entrance NPC must not grant combat or dialogue privileges."""
from hjyy.services.combat import visible
from tests.integration.lv129_support import Loopback


class SceneEvents(Loopback):
    async def test_entrance_npc_selection_is_not_a_combat_target(self):
        peer, role = await self.new_peer(0, level=80)
        row = self.tw.get('spaces.s5.npc', 24)
        await self.arrive(peer, role, 5, row['position'])
        npc = next(a for a in self.world.entrance_npcs[5].values() if a.template == row['npc_no'])
        await peer.wait_for(lambda: npc.guid in role.view.members)
        wire = npc.entity.wire_id
        self.assertIsNone(visible(self.world, role, wire))
        before = role.combat.target
        change = 'combat_change_target'
        await peer.call(change, wire)
        await self.rpc(peer, 'rpc_get_attr', [b'XIUWEI'], back='rpc_get_attr_back')
        self.assertEqual(role.combat.target, before)
        self.assertIsNone(role.view.dialog_npc)
        refused = ('combat', change, 'invalid_target')
        self.assertEqual(self.server.gaps.counts[refused], 0)
        await peer.call('chat_with_npc_begin', dict(npc_id=wire, npc_no=npc.template))
        await peer.wait_for(lambda: role.view.dialog_npc is npc)
        await self.arrive(peer, role, 7, self.tw.get('spaces.s7.npc', 282)['position'])
        await peer.call(change, wire)
        await peer.wait_for(lambda: self.server.gaps.counts[refused] == 1)
        self.assertEqual(role.combat.target, before)
