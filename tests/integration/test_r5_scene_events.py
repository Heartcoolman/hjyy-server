"""R5: selecting an entrance NPC must not grant combat or dialogue privileges."""
from hjyy.protocol.entity_id import new_id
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

    async def test_r6_local_coach_notices_do_not_authorize_server_dialogue(self):
        peer, role = await self.new_peer(0, level=80)
        point = self.tw.get('spaces.s7.transportation_npc', 8)
        # R6 protocol:17442,17489. The original id and No were not logged.
        await self.arrive(peer, role, 7, (-1141.4224853515625, -3.664409637451172, 171.80023193359375))
        wire = self.server.codec.wire(new_id())
        row = dict(npc_id=wire, npc_no=point['Trans_NPC_no'])
        begin, end = 'chat_with_npc_begin', 'chat_with_npc_end'
        start, stop = ('npc_dialog', begin, 'unavailable_target'), ('npc_dialog', end, 'unavailable_target')
        await peer.call(begin, row)
        await peer.wait_for(lambda: role.view.coach_dialog is not None)
        self.assertEqual(role.view.coach_dialog, (7, 8, wire))
        await peer.call(end, row)
        await peer.wait_for(lambda: role.view.coach_dialog is None)
        self.assertEqual((self.server.gaps.counts[start], self.server.gaps.counts[stop]), (0, 0))
        await peer.call(end, row)
        await peer.wait_for(lambda: self.server.gaps.counts[stop] == 1)
        await peer.call(begin, dict(row, npc_id=role.actor.entity.wire_id))
        await peer.wait_for(lambda: self.server.gaps.counts[start] == 1)
        await peer.call(begin, row)
        await peer.wait_for(lambda: role.view.coach_dialog is not None)
        await self.arrive(peer, role, 5, self.tw.get('spaces.s5.npc', 24)['position'])
        self.assertIsNone(role.view.coach_dialog)
        await peer.call(end, row)
        await peer.wait_for(lambda: self.server.gaps.counts[stop] == 2)
        self.assertIsNone(role.view.dialog_npc)
        self.assertIsNone(visible(self.world, role, wire, selection=True))
